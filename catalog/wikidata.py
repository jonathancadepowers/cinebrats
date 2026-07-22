"""Tiny Wikidata lookup (stdlib only) — used to resolve a film's Rotten
Tomatoes slug from its Wikidata QID (property P1258)."""

import json
import urllib.error
import urllib.parse
import urllib.request

API_URL = "https://www.wikidata.org/w/api.php"
REQUEST_TIMEOUT = 15
# Wikidata rejects requests without a descriptive User-Agent (HTTP 403).
USER_AGENT = "CineBrats/1.0 (https://cinebrats.com)"


def rotten_tomatoes_slug(wikidata_id):
    """Return the Rotten Tomatoes ID (P1258), e.g. 'm/my_night_at_mauds', or ''."""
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
        claims = data.get("claims", {}).get("P1258", [])
        if claims:
            return claims[0]["mainsnak"]["datavalue"]["value"]
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError, IndexError):
        pass
    return ""
