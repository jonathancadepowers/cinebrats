"""Passwordless email sign-in (magic links).

The third sign-in option alongside Google/Apple: a member (new or returning)
enters their email, we mail them a one-time link that expires in an hour, and
clicking it signs them in — no password is ever collected or stored.

Two views:

* ``magic_link_request`` (POST) — validate the email, throttle abuse, capture the
  guest's locally-rated films/goals (so they survive being opened in another
  browser), mint a token, and email the link. Never reveals whether an account
  exists (an unknown email just creates the account when the link is clicked).
* ``magic_link_verify`` (GET) — burn the token (single-use), create the account
  if new, log in, apply the carried guest data, and land on their homepage.

Both live under the already-public ``/accounts/`` prefix (see ``ops.middleware``),
so anonymous visitors can reach them.
"""

import contextlib
import ipaddress
import json
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from accounts.models import MagicLinkToken

log = logging.getLogger(__name__)

# Abuse backstops (magic mail is free to trigger, so cap it). Per email, per
# NETWORK (an IPv4 /24 or IPv6 /48 — a bot rotating the last octet shares one
# budget), and site-wide, each per hour. Generous enough for real typo retries;
# the site-wide ceiling bounds what any bot can make us send, whatever it rotates.
MAX_PER_EMAIL_PER_HOUR = 5
MAX_PER_NETWORK_PER_HOUR = 10
MAX_SITEWIDE_PER_HOUR = 15
# A text field the sign-in form keeps out of sight (partials/_email_signin.html).
# A person never fills it; a bot filling every field does.
HONEYPOT_FIELD = "comment"
# Bound the carried guest payload so a crafted request can't bloat the row; the
# importer re-validates every id anyway, so anything junk is simply dropped there.
MAX_GUEST_FILMS = 200
MAX_GUEST_GOALS = 20
MAX_TASTE_ANSWERS = 12
MAX_FAV_FILMS = 10

# allauth's backend logs the user in the same way a social sign-in does (so the
# session, adapters, and account plumbing all behave identically). Explicit
# because AUTHENTICATION_BACKENDS has more than one entry.
LOGIN_BACKEND = "allauth.account.auth_backends.AuthenticationBackend"


def _client_ip(request):
    """The visitor's address. Cloudflare's ``CF-Connecting-IP`` first: the origin
    only answers Cloudflare, so it cannot be forged, whereas a client can put
    anything at the front of ``X-Forwarded-For``."""
    cf = request.META.get("HTTP_CF_CONNECTING_IP", "").strip()
    if cf:
        return cf
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if xff:
        return xff.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "") or "?"


def _network(ip):
    """The block an address belongs to: /24 for IPv4, /48 for IPv6."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    prefix = 24 if addr.version == 4 else 48
    return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))


def _spent(key, limit):
    """Count one request against ``key`` for this clock hour; True if the
    budget was already used up (in which case nothing is counted)."""
    key = f"{key}:{timezone.now():%Y%m%d%H}"
    n = cache.get(key, 0)
    if n >= limit:
        return True
    cache.set(key, n + 1, 3600)
    return False


def _safe_next(request, candidate):
    """A same-host relative path or ``/`` — never an open redirect."""
    if (
        candidate
        and candidate.startswith("/")
        and not candidate.startswith("//")
        and url_has_allowed_host_and_scheme(
            candidate,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
    ):
        return candidate
    return "/"


def _clean_guest(payload):
    """Bound + shape the guest data from the request body. Loose on purpose —
    ``apply_guest_import`` re-validates every film/collection id and clamps
    ratings — but size-capped so it can't be abused to store a huge blob."""
    out = {"paired": bool(payload.get("paired"))}
    films = payload.get("films")
    if isinstance(films, dict):
        out["films"] = {str(k): v for k, v in list(films.items())[:MAX_GUEST_FILMS]}
    goals = payload.get("goals")
    if isinstance(goals, list):
        out["goals"] = goals[:MAX_GUEST_GOALS]
    answers = payload.get("answers")
    if isinstance(answers, dict):
        # keep only the three known taste keys (the importer reads exactly these)
        out["answers"] = {
            k: answers.get(k) for k in ("foreign", "oldest_decade", "focus")
        }
    # The /onboarding wizard's three extra pieces (Taste grid, Top Ten, profile
    # basics) — same loose-shape-now/re-validate-on-import approach as above.
    taste_answers = payload.get("taste_answers")
    if isinstance(taste_answers, dict):
        out["taste_answers"] = {
            str(k): v for k, v in list(taste_answers.items())[:MAX_TASTE_ANSWERS]
        }
    fav_films = payload.get("fav_films")
    if isinstance(fav_films, list):
        out["fav_films"] = fav_films[:MAX_FAV_FILMS]
    # A Letterboxd export parked before sign-up (PendingLetterboxdImport) — an
    # opaque token, claimed and imported on verify by apply_guest_import.
    lb_token = payload.get("lb_token")
    if isinstance(lb_token, str) and 0 < len(lb_token) <= 64:
        out["lb_token"] = lb_token
    profile = payload.get("profile")
    if isinstance(profile, dict):
        out["profile"] = {
            k: profile.get(k)
            for k in (
                "bio",
                "avatar",
                "birth_year",
                "country",
                "region",
                "twitter",
                "letterboxd",
                "website",
            )
        }
    return out


def _throttled(request, email):
    """True if this email, this network or the whole site has requested too
    many links this hour."""
    from datetime import timedelta

    since = timezone.now() - timedelta(hours=1)
    if (
        MagicLinkToken.objects.filter(email=email, created_at__gte=since).count()
        >= MAX_PER_EMAIL_PER_HOUR
    ):
        return True
    # a cache hiccup must never block a legitimate sign-in
    with contextlib.suppress(Exception):
        net = _network(_client_ip(request))
        if _spent(f"mlink:net:{net}", MAX_PER_NETWORK_PER_HOUR):
            return True
        if _spent("mlink:all", MAX_SITEWIDE_PER_HOUR):
            # Once per hour, so a sustained attack is one alert, not hundreds.
            if cache.add(f"mlink:alerted:{timezone.now():%Y%m%d%H}", 1, 3600):
                _notify_infra(
                    "Sign-in email limit reached",
                    f"More than {MAX_SITEWIDE_PER_HOUR} sign-in links were "
                    f"requested this hour; further requests are not being "
                    f"emailed. Latest from network {net}.",
                    level="warning",
                )
            return True
    return False


def _notify_infra(title, message, level="error"):
    """Best-effort admin alert for a systemic email outage (an admin-actionable
    infra failure). Wrapped so a notification hiccup can't mask the send error."""
    with contextlib.suppress(Exception):
        from ops.models import InfraNotification

        InfraNotification.push(title, message, source="magic_link", level=level)


def _send_link(email, link):
    """Send the sign-in email. Returns True on success. A deliverability failure
    is logged + surfaced to admins (never a 500)."""
    ctx = {"link": link, "ttl_hours": 1}
    subject = "Your CineBrats sign-in link"
    text = render_to_string("accounts/email/magic_link.txt", ctx)
    html = render_to_string("accounts/email/magic_link.html", ctx)
    try:
        msg = EmailMultiAlternatives(
            subject, text, settings.DEFAULT_FROM_EMAIL, [email]
        )
        msg.attach_alternative(html, "text/html")
        msg.send()
        return True
    except Exception as exc:
        log.warning("magic-link send failed for %s: %s", email, exc)
        _notify_infra("Magic-link email failed to send", f"{email}: {exc}")
        return False


@require_POST
def magic_link_request(request):
    """Issue + email a one-time sign-in link. Only the in-page script's JSON
    request sends one; a plain form POST is answered and ignored."""
    if request.content_type != "application/json":
        # The plain-form fallback. Every real sign-in goes through the in-page
        # script, and in Nov 2026 a bot used this path alone to mail links to
        # strangers. It is answered exactly as a sent link is, so the bot
        # learns nothing, and nothing is sent.
        log.info(
            "magic-link form post ignored (no script) from %s", _client_ip(request)
        )
        return render(
            request,
            "accounts/magic_link_sent.html",
            {"email": request.POST.get("email", "").strip()},
        )
    try:
        data = json.loads(request.body.decode() or "{}")
    except ValueError:  # UnicodeDecodeError is a ValueError
        data = {}
    email = str(data.get("email", "")).strip()
    next_url = _safe_next(request, str(data.get("next", "")))
    guest = _clean_guest(data)

    def ok(existing=False):
        """``existing`` tells the caller this address already has an account.

        NOTE this is deliberate account enumeration: anyone can probe whether an
        address is registered here. It was a product decision — a visitor who
        types the email they signed up with should be told so at the point of
        typing it, rather than discovering it after following a link. The link
        is still sent either way; it signs them into the account they have.
        """
        return JsonResponse({"ok": True, "existing": existing})

    def err(msg, status=400):
        return JsonResponse({"ok": False, "error": msg}, status=status)

    if str(data.get(HONEYPOT_FIELD) or "").strip():
        log.info("magic-link honeypot filled from %s", _client_ip(request))
        return ok()

    try:
        validate_email(email)
    except ValidationError:
        return err("Enter a valid email address.")
    email = email.lower()

    User = get_user_model()
    existing = User.objects.filter(email__iexact=email).exists()

    # Over budget → act as if it succeeded (don't send more).
    if _throttled(request, email):
        return ok(existing)

    _token, raw = MagicLinkToken.issue(email, next_url=next_url, guest_payload=guest)
    link = request.build_absolute_uri(reverse("magic_link_verify", args=[raw]))
    if not _send_link(email, link):
        return err(
            "We couldn't send the email just now — please try again.", status=502
        )
    return ok(existing)


def daily_counts(days=14):
    """Sign-in links issued and used per UTC day, newest first, for the admin.
    Roughly one used per issued is normal; a column of unused links is a bot."""
    from datetime import timedelta

    from django.db.models import Count
    from django.db.models.functions import TruncDate

    today = timezone.now().date()
    start = today - timedelta(days=days - 1)
    rows = (
        MagicLinkToken.objects.filter(created_at__date__gte=start)
        .annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(issued=Count("pk"), used=Count("used_at"))
    )
    by_day = {r["day"]: r for r in rows}
    out = []
    for i in range(days):
        day = today - timedelta(days=i)
        r = by_day.get(day, {})
        out.append({"day": day, "issued": r.get("issued", 0), "used": r.get("used", 0)})
    return out


@require_http_methods(["GET", "POST"])
def magic_link_verify(request, token):
    """GET shows a one-click confirm page; POST burns the token → create/sign in →
    apply guest data → land.

    Why the two steps: email providers and security scanners (e.g. Proton, corporate
    filters) PREFETCH links with a GET to scan them. If the GET consumed the token,
    that prefetch would burn the single-use link before the human ever clicked, and
    the real click would land on "expired". So GET never mutates — it only shows a
    button that POSTs back here to actually sign in (scanners issue GETs, not POSTs)."""
    if request.method == "GET":
        # Peek (no state change) so a truly dead link still shows the friendly page.
        if MagicLinkToken.peek(token) is None:
            return render(request, "accounts/magic_link_invalid.html", status=410)
        return render(request, "accounts/magic_link_confirm.html", {"token": token})

    obj = MagicLinkToken.consume(token)
    if obj is None:
        # Unknown / already used / expired. 410 Gone — a friendly "request a new
        # one" page, never a login.
        return render(request, "accounts/magic_link_invalid.html", status=410)

    User = get_user_model()
    user = User.objects.filter(email__iexact=obj.email).first()
    created = False
    if user is None:
        # Brand-new account from just an email — profile_slug / avatar /
        # onboarding_state all auto-populate (see User.save), is_staff=False.
        user = User.objects.create_user(email=obj.email)
        created = True

    # Mirror the social-signup contract: a verified allauth EmailAddress so a
    # later Google/Apple sign-in with the same email links to this same account.
    try:
        from allauth.account.models import EmailAddress

        EmailAddress.objects.get_or_create(
            user=user,
            email=user.email,
            defaults={"verified": True, "primary": True},
        )
    except Exception:
        log.exception("magic-link EmailAddress upsert failed for user %s", user.pk)

    login(request, user, backend=LOGIN_BACKEND)

    if created:
        # Fire allauth's signal so the analytics conversion (cb_signed_up) and any
        # other new-signup hooks run exactly as they do for a social sign-up.
        try:
            from allauth.account.signals import user_signed_up

            user_signed_up.send(sender=user.__class__, request=request, user=user)
        except Exception:
            log.exception(
                "magic-link user_signed_up signal failed for user %s", user.pk
            )

    # Apply the guest data carried through the link (works cross-browser). Safe +
    # idempotent, so the same-browser client flush re-running it later is a no-op.
    gp = obj.guest_payload or {}
    if any(
        gp.get(k)
        for k in ("films", "goals", "taste_answers", "fav_films", "profile", "lb_token")
    ):
        try:
            from catalog.views import apply_guest_import

            apply_guest_import(
                user,
                films=gp.get("films") or {},
                goals=gp.get("goals") or [],
                paired=bool(gp.get("paired")),
                answers=gp.get("answers") or {},
                taste_answers=gp.get("taste_answers") or {},
                fav_films=gp.get("fav_films") or [],
                profile=gp.get("profile") or {},
                lb_token=gp.get("lb_token") or None,
                # An existing account signing back in is a LOG-IN: the wizard's
                # answers are additive, and must not replace anything it holds
                # (`created` is False for every account that already existed).
                new_account=created,
            )
        except Exception:
            log.exception("magic-link guest import failed for user %s", user.pk)

    if not created:
        # Safe to say now: they've authenticated, so this reveals nothing to a
        # stranger probing addresses (which is why the REQUEST step stays silent
        # about whether an address is registered).
        messages.info(
            request,
            "Welcome back — that email already had a CineBrats account, "
            "so we signed you in and kept your profile as it was.",
        )
    return redirect(obj.next_url or "/")
