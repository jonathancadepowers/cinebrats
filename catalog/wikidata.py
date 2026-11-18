"""Tiny Wikidata lookup (stdlib only) — used to resolve a film's Rotten
Tomatoes slug from its Wikidata QID (property P1258)."""

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request

API_URL = "https://www.wikidata.org/w/api.php"
REQUEST_TIMEOUT = 15
# Wikidata rejects requests without a descriptive User-Agent (HTTP 403).
USER_AGENT = "CineBrats/1.0 (https://cinebrats.com)"


def rotten_tomatoes_slug(wikidata_id):
    """The film's Rotten Tomatoes ID (P1258), e.g. 'm/my_night_at_mauds'.

    Three answers, and the difference matters to whoever stores it: the slug;
    ``""`` when Wikidata definitely has none; ``None`` when the lookup FAILED
    (a timeout, a throttle, an error reply) and nothing was learned — a caller
    must not overwrite a slug it already holds on a ``None``.
    """
    if not wikidata_id:
        return ""
    params = urllib.parse.urlencode(
        {
            "action": "wbgetclaims",
            "entity": wikidata_id,
            "property": "P1258",
            "format": "json",
        }
    )
    request = urllib.request.Request(
        f"{API_URL}?{params}", headers={"User-Agent": USER_AGENT}
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as resp:
            data = json.loads(resp.read().decode())
        if not isinstance(data, dict) or "error" in data or "claims" not in data:
            return None
        claims = data["claims"].get("P1258", [])
        if claims:
            return claims[0]["mainsnak"]["datavalue"]["value"]
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        OSError,
        ValueError,
        KeyError,
        IndexError,
        AttributeError,
        TypeError,
    ):
        return None
    return ""
