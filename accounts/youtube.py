"""The one thing CineBrats asks YouTube: a video's title.

A Moment is a YouTube clip plus a name, and the clip already has one — so a
pasted link fills the title in by default, and the member edits it only if
they want to. YouTube's public oEmbed endpoint answers that question with no
API key. Best-effort throughout: any failure returns an empty title and the
member simply types one.
"""

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from django.core.cache import cache

log = logging.getLogger(__name__)

OEMBED_URL = "https://www.youtube.com/oembed"
REQUEST_TIMEOUT = 4  # seconds — this runs inside a request
CACHE_TTL = 7 * 24 * 3600  # a title does not change often
_CACHE_PREFIX = "yt_title:"


def _get(url):
    """The single network chokepoint (tests mock here)."""
    with urllib.request.urlopen(url, timeout=REQUEST_TIMEOUT) as resp:
        return json.loads(resp.read().decode())


def video_title(vid):
    """The video's title on YouTube, or ``""`` when it cannot be had."""
    key = f"{_CACHE_PREFIX}{vid}"
    cached = cache.get(key)
    if cached is not None:
        return cached
    url = f"{OEMBED_URL}?" + urllib.parse.urlencode(
        {"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"}
    )
    try:
        title = str(_get(url).get("title") or "").strip()[:120]
    except (OSError, ValueError) as exc:  # URLError and TimeoutError are OSErrors
        log.info("youtube title lookup failed for %s: %s", vid, exc)
        return ""
    cache.set(key, title, CACHE_TTL)
    return title
