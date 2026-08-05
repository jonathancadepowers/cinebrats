"""Outbound webhook delivery for film-log pings.

A generic JSON POST to a user-supplied URL — works with Zapier (Catch Hook), Make,
n8n, or anything that accepts an HTTP webhook. Hardened against SSRF (https-only in
prod, hosts resolving to private/loopback/link-local/reserved IPs are blocked, and
redirects are never followed) and HMAC-signed so the receiver can verify authenticity.

Delivery is **fire-and-forget**: ``fire_film_logged`` spawns a daemon thread, so a
slow or failing endpoint can never block the log request or break it. This matches
CineBrats' in-process-thread stance (Celery deferred); a dyno restart mid-send can
drop a ping, which is acceptable for best-effort pings.
"""

import contextlib
import hashlib
import hmac
import ipaddress
import json
import socket
import threading
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from django.conf import settings
from django.utils import timezone

from .models import Webhook

_TIMEOUT = 8
_USER_AGENT = "CineBrats-Webhook/1.0"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects — a redirect could bounce an allow-listed public host to an
    internal one (SSRF), so we never follow them."""

    def redirect_request(self, *args, **kwargs):
        return None


def is_safe_url(url):
    """True if ``url`` is a public https endpoint safe to POST to. Blocks non-https
    (http allowed only when DEBUG, for local testing) and any host that resolves to
    a private / loopback / link-local / reserved IP (incl. cloud metadata at
    169.254.169.254). Note: this resolves DNS at check time; a determined attacker
    could DNS-rebind between here and the request — acceptable residual risk for a
    best-effort ping from user-owned endpoints."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    scheme = (parts.scheme or "").lower()
    if scheme not in ("https", "http"):
        return False
    if scheme == "http" and not settings.DEBUG:
        return False
    host = parts.hostname
    if not host:
        return False
    port = None
    with contextlib.suppress(ValueError):
        port = parts.port
    try:
        infos = socket.getaddrinfo(host, port or (443 if scheme == "https" else 80))
    except (socket.gaierror, UnicodeError, ValueError, OSError):
        return False
    if not infos:
        return False
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_reserved
            or addr.is_multicast
            or addr.is_unspecified
        ):
            return False
    return True


def build_payload(user, film, rating):
    """The generic JSON body. No email (the identity rule) — ``profile_slug``
    identifies the user; ``rating`` is the [0,1] resonance score."""
    from catalog.models import CollectionFilm

    year = film.release_date.year if film.release_date else None
    colls = [
        {"name": cf.collection.name, "slug": cf.collection.slug}
        for cf in CollectionFilm.objects.filter(film=film)
        .select_related("collection")
        .order_by("collection__name")
        if cf.collection_id
    ]
    return {
        "event": "film_logged",
        "logged_at": timezone.now().isoformat(),
        "user": {"profile_slug": user.profile_slug},
        "film": {
            "tmdb_id": film.tmdb_id,
            "title": film.title,
            "year": year,
            "director": film.director or "",
            "rating": float(rating),
        },
        "collections": colls,
    }


def _http_post(url, body, headers):
    """POST and return the HTTP status code. Raises on network/HTTP error. Isolated
    so tests can patch it without real sockets."""
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(req, timeout=_TIMEOUT) as resp:
        return resp.status


def deliver(webhook, payload):
    """POST ``payload`` to one webhook, recording its delivery status. Returns True
    on a 2xx. Never raises — a failure is recorded, and the streak auto-disables the
    webhook once it hits ``AUTO_DISABLE_AFTER``."""
    body = json.dumps(payload).encode()
    ok, status, err = False, "", ""
    if not is_safe_url(webhook.url):
        status, err = "blocked", "URL is not a public https endpoint"
    else:
        sig = hmac.new(webhook.secret.encode(), body, hashlib.sha256).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "User-Agent": _USER_AGENT,
            "X-CineBrats-Event": payload.get("event", ""),
            "X-CineBrats-Signature": f"sha256={sig}",
        }
        try:
            code = _http_post(webhook.url, body, headers)
            status, ok = str(code), 200 <= code < 300
        except urllib.error.HTTPError as exc:
            status, err = str(exc.code), f"HTTP {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            status, err = "error", exc.__class__.__name__

    webhook.last_status = status
    webhook.last_error = err[:300]
    if ok:
        webhook.last_delivered_at = timezone.now()
        webhook.failure_count = 0
        fields = ["last_status", "last_error", "last_delivered_at", "failure_count"]
    else:
        webhook.failure_count += 1
        fields = ["last_status", "last_error", "failure_count"]
        if webhook.failure_count >= Webhook.AUTO_DISABLE_AFTER:
            webhook.enabled = False
            fields.append("enabled")
    with contextlib.suppress(Exception):
        webhook.save(update_fields=fields)
    return ok


def _dispatch(webhooks, payload):
    """Spawn a daemon thread that delivers ``payload`` to each webhook. Isolated so
    tests can patch it (they don't want a real background thread)."""

    def run():
        for wh in webhooks:
            with contextlib.suppress(Exception):
                deliver(wh, payload)

    threading.Thread(target=run, daemon=True).start()


def fire_film_logged(user, film, rating):
    """Best-effort: ping every enabled webhook the user has, off the request thread.
    Never raises into the caller (a webhook hiccup must never break logging).

    No-op unless the user has flipped the ``webhooks_enabled`` master switch — the
    feature is OFF for everyone by default, even if Webhook rows somehow exist."""
    with contextlib.suppress(Exception):
        if not getattr(user, "webhooks_enabled", False):
            return
        hooks = list(Webhook.objects.filter(user=user, enabled=True))
        if not hooks:
            return
        _dispatch(hooks, build_payload(user, film, rating))
