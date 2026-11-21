"""Writing visitors, page views and events.

The middleware and the event endpoint both come through here, so the rules on
what is kept (and what never is) live in one place:

* a path is kept without its query string, and any URL argument that is a
  one-time credential (a sign-in link's token, a confirmation key) is replaced
  by ``*`` so a working link never lands in the table;
* of the query string only parameter NAMES are kept, plus a campaign tag built
  from ``ref`` and ``utm_*`` values reduced to ``[a-z0-9._-]``;
* the referrer is kept as a host only, and blank when it is this site;
* the address is never kept; ``network_hash`` is a keyed hash of its /24 or
  /48, used only to spot a flood.
"""

import hashlib
import re
import secrets
from datetime import timedelta
from urllib.parse import urlparse

from django.conf import settings
from django.core.cache import cache
from django.db.models import Count
from django.urls import Resolver404, resolve
from django.utils import timezone

from ops.net import client_ip, network

from . import bots
from .models import PageView, Visitor

COOKIE = "cb_vid"
MAX_AGE = 365 * 24 * 3600
EXCLUDED_CACHE_KEY = "an:excluded-networks"
EXCLUDED_CACHE_SECONDS = 300

VID_RE = re.compile(r"^[0-9a-f]{32}$")

REF_PARAM = "ref"
UTM_PARAMS = ("utm_source", "utm_medium", "utm_campaign")
CAMPAIGN_MAX = 40
MAX_QUERY_KEYS = 20

# URL arguments that are credentials: never stored, whatever route carries them.
SECRET_KWARGS = frozenset({"token", "key", "uidb36", "uidb64"})

# Never a page view: files fetched by machines, the staff console, assets.
EXCLUDED_PREFIXES = ("/static/", "/media/", "/admin/", "/.well-known/", "/stats/")
EXCLUDED_PATHS = frozenset({"/robots.txt", "/sitemap.xml", "/favicon.ico"})

_TOKEN_OK = re.compile(r"[^a-z0-9._-]+")
_HANDHELD = re.compile(r"Mobi|Android|iPhone|iPad|iPod", re.IGNORECASE)
_OWN_HOSTS = ("cinebrats.com",)


def excluded_networks():
    """The hashes of our own networks, from the cache (one read per request);
    rebuilt from the table when missing, and dropped whenever one changes."""
    from .models import ExcludedNetwork

    hashes = cache.get(EXCLUDED_CACHE_KEY)
    if hashes is None:
        hashes = frozenset(
            ExcludedNetwork.objects.values_list("network_hash", flat=True)
        )
        cache.set(EXCLUDED_CACHE_KEY, hashes, EXCLUDED_CACHE_SECONDS)
    return hashes


def forget_excluded_networks():
    cache.delete(EXCLUDED_CACHE_KEY)


def _decide(request):
    if not getattr(settings, "ANALYTICS_ENABLED", True):
        return True
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated and user.is_staff:
        return True
    if network_hash(request) in excluded_networks():
        return True
    vid = cookie_vid(request)
    return bool(vid) and Visitor.objects.filter(vid=vid, user__is_staff=True).exists()


def tracking_off(request):
    """The one answer to "do we record this request": not when analytics is
    switched off, not for staff, not from one of our own networks, and not from
    a browser that has ever been signed in as staff (so a logged-out visit from
    it is ours too). Nothing is written and no cookie is set. Worked out once
    per request."""
    off = getattr(request, "_analytics_off", None)
    if off is None:
        off = _decide(request)
        request._analytics_off = off
    return off


def excluded_path(path):
    if path in EXCLUDED_PATHS or any(path.startswith(p) for p in EXCLUDED_PREFIXES):
        return True
    # Search Console's ownership file (/google<id>.html) is fetched by Google.
    return path.startswith("/google") and path.endswith(".html")


def cookie_vid(request):
    vid = request.COOKIES.get(COOKIE, "")
    return vid if VID_RE.match(vid) else None


def new_vid():
    return secrets.token_hex(16)


def _token(value, cap=CAMPAIGN_MAX):
    v = _TOKEN_OK.sub("-", str(value or "").strip().lower()).strip("-")
    return v[:cap]


def campaign_from(params):
    """``ref`` first, then utm source / medium / campaign, joined with ``/``.
    Blank when the link carried none of them."""
    parts = [_token(params.get(REF_PARAM))]
    parts += [_token(params.get(k)) for k in UTM_PARAMS]
    return "/".join(p for p in parts if p)[:CAMPAIGN_MAX]


def query_keys(params):
    return sorted({k[:40] for k in params})[:MAX_QUERY_KEYS]


def safe_path(path):
    """The path as stored: capped, with any credential argument replaced."""
    path = (path or "/")[:400]
    try:
        match = resolve(path)
    except Resolver404:
        return path[:200]
    for name, value in match.kwargs.items():
        if name in SECRET_KWARGS and value:
            path = path.replace(str(value), "*")
    return path[:200]


def referrer_host(request):
    host = (urlparse(request.headers.get("Referer", "") or "").hostname or "").lower()
    own = {h.lower() for h in _OWN_HOSTS}
    own.add(request.get_host().split(":")[0].lower())
    if host in own or any(host.endswith("." + h) for h in own):
        return ""
    return host[:100]


def device_class(request):
    ua = request.headers.get("User-Agent", "") or ""
    return "handheld" if _HANDHELD.search(ua) else "desktop"


def country(request):
    c = request.headers.get("CF-IPCountry", "").strip().upper()
    return c if re.fullmatch(r"[A-Z0-9]{2}", c) else ""


def network_hash(request):
    cached = getattr(request, "_analytics_net", None)
    if cached is None:
        block = network(client_ip(request))
        cached = hashlib.sha256((block + settings.SECRET_KEY).encode()).hexdigest()
        request._analytics_net = cached
    return cached


def _member(request):
    user = getattr(request, "user", None)
    return user if user is not None and user.is_authenticated else None


def link(visitor, user):
    """Point an unlinked visitor at a member, once. A visitor already linked
    keeps its member, whoever signs in on that browser later."""
    if visitor is None or user is None or visitor.user_id is not None:
        return
    now = timezone.now()
    if Visitor.objects.filter(pk=visitor.pk, user__isnull=True).update(
        user=user, linked_at=now
    ):
        visitor.user_id, visitor.linked_at = user.pk, now


def _periodic(net, landing, now):
    """Whether this new visitor completes a periodic pattern; when it does, the
    earlier visitors of the pattern are flagged too."""
    if not bots.periodic_visitor(net, landing):
        return False
    _flag_periodic(net, landing, now)
    return True


def _flag_periodic(net, landing, now):
    """The earlier visitors of a periodic pattern (see
    ``bots.periodic_visitor``) were counted as people until the pattern showed:
    flag the ones from this network that landed on this page inside the window
    and read nothing else, with their page views."""
    since = now - timedelta(seconds=bots.PERIODIC_WINDOW_SECONDS)
    one_page = (
        Visitor.objects.filter(
            network_hash=net,
            first_landing=landing,
            first_seen_at__gte=since,
            is_bot=False,
            user__isnull=True,
        )
        .annotate(n=Count("page_views"))
        .filter(n__lte=1)
        .values_list("pk", flat=True)
    )
    pks = list(one_page)
    if pks:
        Visitor.objects.filter(pk__in=pks).update(is_bot=True)
        PageView.objects.filter(visitor_id__in=pks).update(is_bot=True)


def record_page_view(request, response, vid, is_new, *, force_bot=False):
    """Find or create this browser's Visitor, link it to a signed-in member,
    and write the page view when the page was served (200) or missing (404)."""
    now = timezone.now()
    member = _member(request)
    net = network_hash(request)
    flooding = bots.network_flooding(net)
    bot = force_bot or flooding or bots.looks_like_a_bot(request)
    campaign = campaign_from(request.GET)
    referrer = referrer_host(request)
    device = device_class(request)
    where = country(request)

    visitor = None if is_new else Visitor.objects.filter(vid=vid).first()
    if visitor is None and not member and not bot:
        bot = _periodic(net, safe_path(request.path), now)
    if visitor is None:
        visitor, _ = Visitor.objects.get_or_create(
            vid=vid,
            defaults={
                "first_seen_at": now,
                "last_seen_at": now,
                "first_referrer": referrer,
                "first_landing": safe_path(request.path),
                "first_campaign": campaign,
                "first_device": device,
                "first_country": where,
                "is_bot": bot,
                "network_hash": net,
                "user": member,
                "linked_at": now if member else None,
            },
        )
    else:
        changes = {"last_seen_at": now}
        if bot and not visitor.is_bot:
            changes["is_bot"] = True
        Visitor.objects.filter(pk=visitor.pk).update(**changes)
        visitor.is_bot = visitor.is_bot or bot
    link(visitor, member)

    if response.status_code not in (200, 404):
        return None
    return PageView.objects.create(
        visitor=visitor,
        at=now,
        path=safe_path(request.path),
        query_keys=query_keys(request.GET),
        campaign=campaign,
        referrer_host=referrer,
        device=device,
        country=where,
        user=member,
        status=response.status_code,
        is_bot=bot or visitor.is_bot,
    )
