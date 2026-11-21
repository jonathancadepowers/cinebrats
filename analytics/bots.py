"""Telling a bot from a person, at the moment a row is written.

Five signs, any one enough: a user agent naming a crawler, script or headless
browser; a request for an address only a vulnerability scanner asks for; no
``Accept-Language`` header (every real browser sends one); a network block
that has asked for more pages in an hour than a person reads; or a network
that keeps sending a "new visitor" to the same page, one page each, the way an
uptime monitor checks a site every quarter of an hour (``periodic_visitor``). A client that
does not ask for HTML at all and is not a browser is recorded as a bot by the
middleware (see ``scripted``).
The list is lowercase substrings of the user agent, kept by hand.
"""

import hashlib
import re
import time

from django.core.cache import cache
from django.utils import timezone

BOT_UA_MARKERS = (
    "bot",
    "crawl",
    "spider",
    "slurp",
    "headless",
    "python-requests",
    "python-urllib",
    "aiohttp",
    "httpx",
    "curl/",
    "wget",
    "go-http-client",
    "java/",
    "okhttp",
    "axios",
    "node-fetch",
    "undici",
    "scrapy",
    "phantomjs",
    "puppeteer",
    "playwright",
    "selenium",
    "lighthouse",
    "facebookexternalhit",
    "embedly",
    "preview",
    "pingdom",
    "uptime",
    "monitor",
    "feedfetcher",
    "ia_archiver",
    "dataprovider",
)

# Addresses only a vulnerability scanner asks for: a WordPress or PHP admin
# page, a script file, a dotfile holding secrets. This site serves none of them.
PROBE_PATH = re.compile(
    r"\.(php\d?|aspx?|jsp|cgi|env|ini|bak|sql)$"
    r"|^/(wp-|wordpress|xmlrpc|phpmyadmin|pma/|myadmin|cgi-bin|vendor/|"
    r"\.env|\.git|\.aws|\.ssh|\.svn|\.ds_store|server-status|actuator)",
    re.IGNORECASE,
)

# The visitor cookie (analytics.recording.COOKIE), named here to avoid a cycle.
COOKIE_NAME = "cb_vid"

# Page views from one network block in one clock hour past which it is a flood.
MAX_VIEWS_PER_NETWORK_PER_HOUR = 300


def ua_is_bot(user_agent):
    ua = (user_agent or "").strip().lower()
    return not ua or any(m in ua for m in BOT_UA_MARKERS)


def is_probe(path):
    return bool(PROBE_PATH.search(path or ""))


def looks_like_a_bot(request):
    """The signs a single request carries: its user agent, its headers and
    the address it asked for."""
    if ua_is_bot(request.headers.get("User-Agent", "")) or is_probe(request.path):
        return True
    return not request.headers.get("Accept-Language", "").strip()


def network_flooding(network_hash):
    """Count one page view against this network for the clock hour; True once
    it is past the hourly ceiling."""
    if not network_hash:
        return False
    key = f"an:net:{network_hash[:16]}:{timezone.now():%Y%m%d%H}"
    try:
        n = cache.get(key, 0) + 1
        cache.set(key, n, 3600)
    except Exception:
        return False
    return n > MAX_VIEWS_PER_NETWORK_PER_HOUR


# An uptime monitor or scanner keeps no cookie, so every check arrives as a new
# visitor who reads one page and leaves. PERIODIC_MIN_VISITORS of those from
# one network to one page inside PERIODIC_WINDOW_SECONDS is a machine.
PERIODIC_MIN_VISITORS = 4
PERIODIC_WINDOW_SECONDS = 3 * 3600


def periodic_visitor(network_hash, path):
    """Count a new visitor landing on ``path`` from this network; True once
    ``PERIODIC_MIN_VISITORS`` have done so inside the sliding window."""
    if not network_hash:
        return False
    digest = hashlib.sha256(path.encode()).hexdigest()[:16]
    key = f"an:per:{network_hash[:16]}:{digest}"
    now = time.time()
    try:
        seen = [t for t in cache.get(key, []) if now - t < PERIODIC_WINDOW_SECONDS]
        seen.append(now)
        cache.set(key, seen[-50:], PERIODIC_WINDOW_SECONDS)
    except Exception:
        return False
    return len(seen) >= PERIODIC_MIN_VISITORS


def scripted(request):
    """A client that did not ask for HTML and is not a browser: a browser
    sends ``Sec-Fetch-Mode`` with every request, a script does not. Such a
    request is recorded as a bot rather than skipped, so it is counted."""
    return (
        not request.headers.get("Sec-Fetch-Mode") and COOKIE_NAME not in request.COOKIES
    )
