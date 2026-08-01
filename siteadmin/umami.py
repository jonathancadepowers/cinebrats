"""Thin, read-only client for the Umami Cloud REST API — powers the /admin ->
Analytics -> Visitors page. No data is persisted; every call is a live passthrough.

Auth is the ``x-umami-api-key`` header (a per-environment secret, settings.UMAMI_
API_KEY). A ``User-Agent`` is REQUIRED — the Cloudflare edge in front of the API
returns 403 without one. ``_get`` is the single network chokepoint (tests mock it;
the suite blocks real sockets)."""

import json
import time
import urllib.error
import urllib.request

from django.conf import settings

# Range key -> lookback in days. "all" uses a far-back start (before the site
# existed) so the API returns everything it still retains.
RANGES = {"72h": 3, "week": 7, "month": 30, "all": 3650}
DEFAULT_RANGE = "72h"

_PAGE_SIZE = 100
_MAX_SESSIONS = 2000  # hard cap so "all time" can never run away
_TIMEOUT = 15


class UmamiError(Exception):
    """Any failure talking to Umami (missing config, HTTP error, bad payload)."""


def is_configured():
    return bool(
        (settings.UMAMI_API_KEY or "").strip()
        and (settings.UMAMI_WEBSITE_ID or "").strip()
    )


def _get(path):
    """GET {UMAMI_API_URL}{path} -> parsed JSON. Raises UmamiError on any problem."""
    key = (settings.UMAMI_API_KEY or "").strip()
    if not key:
        raise UmamiError("UMAMI_API_KEY is not set")
    url = settings.UMAMI_API_URL.rstrip("/") + path
    # Fixed https host (settings.UMAMI_API_URL), never user-supplied — S310 is
    # allow-listed for this file in pyproject / .qlty (mirrors tmdb/wikidata).
    req = urllib.request.Request(
        url,
        headers={
            "x-umami-api-key": key,
            "Accept": "application/json",
            "User-Agent": "cinebrats-admin/1.0",  # required; Cloudflare 403s without it
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        raise UmamiError(f"Umami API returned {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise UmamiError(f"Could not reach Umami ({exc.__class__.__name__})") from exc


def _range_ms(range_key):
    days = RANGES.get(range_key, RANGES[DEFAULT_RANGE])
    end = int(time.time() * 1000)
    return end - days * 86400 * 1000, end


def list_sessions(range_key=DEFAULT_RANGE):
    """Every session in the window, newest-first. Pages through the API up to
    _MAX_SESSIONS. Returns (sessions, truncated) where truncated is True if the
    cap was hit."""
    wid = (settings.UMAMI_WEBSITE_ID or "").strip()
    start, end = _range_ms(range_key)
    out, page, truncated = [], 1, False
    while True:
        payload = _get(
            f"/websites/{wid}/sessions"
            f"?startAt={start}&endAt={end}&page={page}&pageSize={_PAGE_SIZE}"
        )
        rows = payload.get("data") or []
        out.extend(rows)
        if len(out) >= _MAX_SESSIONS:
            out = out[:_MAX_SESSIONS]
            truncated = True
            break
        if len(rows) < _PAGE_SIZE:  # last page
            break
        page += 1
    # Newest activity first (reverse chronological by last-seen).
    out.sort(key=lambda s: s.get("lastAt") or s.get("createdAt") or "", reverse=True)
    return out, truncated


def converted_session_ids(range_key=DEFAULT_RANGE):
    """The set of session ids that fired the `signed_up` event in the window — the
    conversions. One filtered call (signups are rare), paged for safety."""
    wid = (settings.UMAMI_WEBSITE_ID or "").strip()
    start, end = _range_ms(range_key)
    ids, page = set(), 1
    while True:
        payload = _get(
            f"/websites/{wid}/events?startAt={start}&endAt={end}"
            f"&event=signed_up&page={page}&pageSize={_PAGE_SIZE}"
        )
        rows = payload.get("data") or []
        for r in rows:
            if r.get("sessionId"):
                ids.add(r["sessionId"])
        if len(rows) < _PAGE_SIZE or page >= 50:
            break
        page += 1
    return ids


def session_activity(session_id, range_key=DEFAULT_RANGE):
    """One session's activity timeline (pageviews + named events), oldest-first,
    plus the distinct pages it visited (in first-seen order). Returns
    ``{"pages": [...], "events": [...], "activity": [...]}``."""
    wid = (settings.UMAMI_WEBSITE_ID or "").strip()
    start, end = _range_ms(range_key)
    raw = _get(
        f"/websites/{wid}/sessions/{session_id}/activity?startAt={start}&endAt={end}"
    )
    # API returns newest-first; present the visitor's journey oldest-first.
    activity = sorted(raw or [], key=lambda a: a.get("createdAt") or "")
    pages, seen = [], set()
    events = []
    for a in activity:
        # eventType 1 = pageview, 2 = custom event (Umami convention).
        path = a.get("urlPath")
        if a.get("eventType") == 1 and path and path not in seen:
            seen.add(path)
            pages.append(path)
        name = a.get("eventName")
        if a.get("eventType") == 2 and name:
            events.append(name)
    return {"pages": pages, "events": events, "activity": activity}
