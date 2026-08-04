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
# Umami Cloud occasionally returns a transient 5xx (or a brief network blip) under
# load; retry a few times before surfacing an error, so a momentary hiccup doesn't
# fail the Visitors page or fire a scheduled-job alert. 4xx is a real request
# problem and is never retried.
_RETRIES = 3
_RETRY_BACKOFF = 0.6  # seconds, ×attempt (0.6s, 1.2s)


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
    last = None
    for attempt in range(_RETRIES):
        try:
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            # 4xx is a real request problem — fail fast. 5xx is a transient server
            # error — remember it and retry.
            if not (500 <= exc.code < 600):
                raise UmamiError(f"Umami API returned {exc.code}") from exc
            last = UmamiError(f"Umami API returned {exc.code}")
        except (urllib.error.URLError, TimeoutError) as exc:
            last = UmamiError(f"Could not reach Umami ({exc.__class__.__name__})")
        except ValueError as exc:  # malformed JSON body — not retryable
            raise UmamiError(
                f"Could not reach Umami ({exc.__class__.__name__})"
            ) from exc
        if attempt < _RETRIES - 1:
            time.sleep(_RETRY_BACKOFF * (attempt + 1))
    raise last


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


_MAX_EVENT_PAGES = 60  # safety cap for the per-session metrics pass (~6k events)


def _iso_dt(ts):
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def session_metrics(range_key=DEFAULT_RANGE):
    """One pass over the window's raw events → per-session ``{last_visit_seconds,
    converted}``. ``last_visit_seconds`` is the duration of the session's MOST
    RECENT visit only (Umami groups activity into visits via ``visitId``), and it
    stops at the ``signed_up`` event if the user converted during that visit —
    time after sign-up isn't counted. Best-effort; capped for huge ranges."""
    from collections import defaultdict

    wid = (settings.UMAMI_WEBSITE_ID or "").strip()
    start, end = _range_ms(range_key)
    # sid -> {visits, converted, member, entry_ts, entry_path}
    sess = defaultdict(
        lambda: {
            "visits": {},
            "converted": False,
            "member": False,
            "entry_ts": None,
            "entry_path": None,
        }
    )
    page = 1
    while True:
        payload = _get(
            f"/websites/{wid}/events?startAt={start}&endAt={end}"
            f"&page={page}&pageSize={_PAGE_SIZE}"
        )
        rows = payload.get("data") or []
        for r in rows:
            sid, vid, ts = r.get("sessionId"), r.get("visitId"), r.get("createdAt")
            if not sid or not ts:
                continue
            s = sess[sid]
            v = s["visits"].setdefault(vid, {"min": ts, "max": ts, "signup": None})
            if ts < v["min"]:
                v["min"] = ts
            if ts > v["max"]:
                v["max"] = ts
            # entry page = the path of the earliest activity that carries one
            path = r.get("urlPath")
            if path and (s["entry_ts"] is None or ts < s["entry_ts"]):
                s["entry_ts"] = ts
                s["entry_path"] = path
            name = r.get("eventName")
            if name == "signed_up":
                s["converted"] = True
                if v["signup"] is None or ts < v["signup"]:
                    v["signup"] = ts
            elif name == "member_view":
                s["member"] = True
        if len(rows) < _PAGE_SIZE or page >= _MAX_EVENT_PAGES:
            break
        page += 1

    out = {}
    for sid, s in sess.items():
        secs = None
        if s["visits"]:
            # the most recent visit (greatest last-activity timestamp)
            v = max(s["visits"].values(), key=lambda x: x["max"])
            end_ts = v["signup"] or v["max"]  # stop counting at sign-up
            a, b = _iso_dt(v["min"]), _iso_dt(end_ts)
            if a and b:
                secs = max(0, int((b - a).total_seconds()))
        out[sid] = {
            "last_visit_seconds": secs,
            "converted": s["converted"],
            # pure logged-in session (was a member throughout, never signed up here)
            # → excluded from Visitors; a signup session keeps its signed_up event.
            "member_only": s["member"] and not s["converted"],
            # the page they landed on ("/" = homepage)
            "entry_path": s["entry_path"],
        }
    return out


def session_activity(session_id, range_key=DEFAULT_RANGE):
    """One session's activity timeline (pageviews + named events), oldest-first,
    plus the distinct pages it visited and referrer domains it arrived from (both in
    first-seen order). Returns ``{"pages", "events", "referrers", "activity"}``."""
    wid = (settings.UMAMI_WEBSITE_ID or "").strip()
    start, end = _range_ms(range_key)
    raw = _get(
        f"/websites/{wid}/sessions/{session_id}/activity?startAt={start}&endAt={end}"
    )
    # API returns newest-first; present the visitor's journey oldest-first.
    activity = sorted(raw or [], key=lambda a: a.get("createdAt") or "")
    pages, seen = [], set()
    referrers, seen_ref = [], set()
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
        # where they came from (external referrer domains; blank = direct/none)
        ref = (a.get("referrerDomain") or "").strip()
        if ref and ref != wid and ref not in seen_ref:
            seen_ref.add(ref)
            referrers.append(ref)
    return {
        "pages": pages,
        "events": events,
        "referrers": referrers,
        "activity": activity,
    }
