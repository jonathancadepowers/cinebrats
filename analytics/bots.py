"""Telling a bot from a person, at the moment a row is written.

Three signs, any one enough: a user agent naming a crawler, script or headless
browser; no ``Accept-Language`` header (every real browser sends one); or a
network block that has asked for more pages in an hour than a person reads.
The list is lowercase substrings of the user agent, kept by hand.
"""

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

# Page views from one network block in one clock hour past which it is a flood.
MAX_VIEWS_PER_NETWORK_PER_HOUR = 300


def ua_is_bot(user_agent):
    ua = (user_agent or "").strip().lower()
    return not ua or any(m in ua for m in BOT_UA_MARKERS)


def looks_like_a_bot(request):
    """The signs a single request carries: its user agent and its headers."""
    if ua_is_bot(request.headers.get("User-Agent", "")):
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
