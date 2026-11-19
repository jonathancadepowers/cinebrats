"""Minimal TMDB integration (stdlib only).

Films are TMDB-sourced: the TMDB fields on ``Film`` are a refreshable cache
tracked by ``tmdb_synced_at`` (6-month rule). ``sync_film`` enforces our rule
that a film with no TMDB release date must hard-fail rather than be stored.
"""

import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from . import wikidata
from .models import Film

BASE_URL = "https://api.themoviedb.org/3"
REQUEST_TIMEOUT = 15

# Cache namespace for by-id movie hydration (favorites). Bump the version
# suffix whenever the shape of the cached dict changes so stale entries (from an
# older shape) are ignored rather than served. v2 adds director fields.
_MOVIE_CACHE_PREFIX = "tmdb:movie:v3:"  # v3 adds "overview"


class TMDBError(Exception):
    pass


def _get(path, **params):
    key = getattr(settings, "TMDB_API_KEY", "")
    if not key:
        raise TMDBError("TMDB_API_KEY is not set (see .env).")
    params["api_key"] = key
    url = f"{BASE_URL}{path}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=REQUEST_TIMEOUT) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise TMDBError(f"TMDB {path} -> HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise TMDBError(f"TMDB {path} request failed: {exc}") from exc


def search_movie(title, year=None):
    """Return TMDB search results (list) for a title, optionally filtered by year."""
    params = {"query": title}
    if year:
        params["year"] = year
    return _get("/search/movie", **params).get("results", [])


def get_movie(tmdb_id):
    """Return full TMDB movie details."""
    return _get(f"/movie/{tmdb_id}")


def discover_recent(days=75, min_votes=50):
    """TMDB Discover: the most popular films released in the last ``days``
    days, as TMDB's result list. ``min_votes`` keeps out titles nobody has
    rated yet, which is what separates a new release people are seeing from
    a listing. No LLM anywhere near it — this is a plain catalogue query."""
    today = timezone.localdate()
    since = today - timedelta(days=days)
    return _get(
        "/discover/movie",
        sort_by="popularity.desc",
        include_adult="false",
        include_video="false",
        **{
            "primary_release_date.gte": since.isoformat(),
            "primary_release_date.lte": today.isoformat(),
            "vote_count.gte": min_votes,
        },
    ).get("results", [])


def movie_directors(tmdb_id):
    """Comma-joined director name(s) for a TMDB movie, or '' on any failure.
    Used to snapshot a campaign's proposed film without creating a Film row."""
    try:
        data = _get(f"/movie/{tmdb_id}", append_to_response="credits")
        crew = (data.get("credits") or {}).get("crew", [])
        return ", ".join(
            c["name"] for c in crew if c.get("job") == "Director" and c.get("name")
        )
    except Exception:
        return ""


def search_person(query):
    """Return TMDB person search results (list) — used by the settings IMDb
    autocomplete so a member can find their own credits page by name."""
    return _get("/search/person", query=query).get("results", [])


# IMDb ids for a TMDB person rarely change; cache the resolution briefly to
# avoid a second round-trip when the same pick is re-saved.
_PERSON_IMDB_PREFIX = "tmdb:person_imdb:v1:"


def person_imdb_id(tmdb_person_id):
    """Resolve a TMDB person id to their IMDb name id (``nm…``), or ``""`` if
    none/unresolvable. Cached; degrades gracefully on TMDB errors."""
    key = f"{_PERSON_IMDB_PREFIX}{tmdb_person_id}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    try:
        imdb = _get(f"/person/{tmdb_person_id}/external_ids").get("imdb_id") or ""
    except TMDBError:
        return ""
    cache.set(key, imdb)
    return imdb


def _trim_movie(data):
    """Reduce a TMDB movie payload to the fields the profile displays. Requires
    the payload to have been fetched with ``append_to_response=credits`` for the
    director fields."""
    year = (data.get("release_date") or "")[:4]
    poster_path = data.get("poster_path")
    tmdb_id = data.get("id")
    crew = (data.get("credits") or {}).get("crew", [])
    directors = [
        c["name"] for c in crew if c.get("job") == "Director" and c.get("name")
    ]
    director = directors[0] if directors else ""
    return {
        "tmdb_id": tmdb_id,
        "title": data.get("title") or data.get("original_title") or "",
        "overview": data.get("overview") or "",
        "year": year,
        "director": director,
        "director_last": director.split()[-1] if director else "",
        "poster_url": (
            f"https://image.tmdb.org/t/p/w342{poster_path}" if poster_path else ""
        ),
        "tmdb_url": f"https://www.themoviedb.org/movie/{tmdb_id}",
    }


def movie_basics(tmdb_id):
    """Basic display metadata for one TMDB movie, served from the server-side
    cache and fetched from TMDB on a miss. Returns a trimmed dict, or ``None``
    if the id can't be resolved (so a bad/removed id degrades gracefully)."""
    key = f"{_MOVIE_CACHE_PREFIX}{tmdb_id}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    try:
        trimmed = _trim_movie(_get(f"/movie/{tmdb_id}", append_to_response="credits"))
    except TMDBError:
        return None
    cache.set(key, trimmed)  # uses the CACHES 'default' TTL (7 days)
    return trimmed


def hydrate_favorites(tmdb_ids):
    """Hydrate an ordered list of TMDB ids into display dicts, preserving order
    and dropping any that fail to resolve. Cheap on warm cache; at most one
    TMDB call per uncached id."""
    out = []
    for tmdb_id in tmdb_ids:
        basics = movie_basics(tmdb_id)
        if basics:
            out.append(basics)
    return out


# How many backdrops to keep per film: the row on the Watch Guide shows four,
# and a few spare cost nothing.
_BACKDROPS_KEPT = 8
# A backdrop is a 16:9 still. TMDB holds the odd mis-shaped upload; anything
# far off that shape would be cropped badly in a row of 16:9 frames.
_BACKDROP_ASPECT = (1.6, 1.95)
_BACKDROP_MIN_WIDTH = 1000


def pick_backdrops(images):
    """The film's best TEXT-FREE backdrops, best first, as TMDB file paths.

    ``images`` is the ``images`` block of a movie payload. Only backdrops TMDB
    marks as carrying no language are taken — one with a language set has the
    title or a tagline printed across it, and a row of stills should be stills.
    Ranked as TMDB's own users rate them (average, then how many voted).
    """
    out = []
    for img in (images or {}).get("backdrops") or []:
        if not isinstance(img, dict) or img.get("iso_639_1"):
            continue
        path = img.get("file_path")
        if not isinstance(path, str) or not path.startswith("/") or "/" in path[1:]:
            continue
        try:
            aspect = float(img.get("aspect_ratio") or 0)
            width = int(img.get("width") or 0)
            rank = (
                float(img.get("vote_average") or 0),
                int(img.get("vote_count") or 0),
            )
        except (TypeError, ValueError):
            continue
        if not (_BACKDROP_ASPECT[0] <= aspect <= _BACKDROP_ASPECT[1]):
            continue
        if width < _BACKDROP_MIN_WIDTH:
            continue
        out.append((rank, path))
    # Stable: equal ratings keep TMDB's own order.
    out.sort(key=lambda pair: pair[0], reverse=True)
    seen, paths = set(), []
    for _rank, path in out:
        if path not in seen:
            seen.add(path)
            paths.append(path)
    return paths[:_BACKDROPS_KEPT]


def _minutes(value):
    """A TMDB running time as whole minutes, or None when there is none."""
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return None
    return minutes if 0 < minutes < 32768 else None


def movie_runtime(tmdb_id):
    """A film's running time in minutes straight from TMDB, or None when TMDB
    has none or cannot be reached — never raises. For asking about a film we
    may not hold yet."""
    try:
        return _minutes(get_movie(tmdb_id).get("runtime"))
    except Exception:
        return None


def sync_film(tmdb_id):
    """Fetch a movie from TMDB and create/update the matching Film.

    Hard-fails if TMDB has no release date (our ingestion rule). Sets
    tmdb_synced_at to now (UTC). Returns (film, created).
    """
    # ``images`` rides along on the same call. ``include_image_language=null``
    # asks for the text-free ones only, which is all ``pick_backdrops`` keeps.
    data = _get(
        f"/movie/{tmdb_id}",
        append_to_response="credits,external_ids,images",
        include_image_language="null",
    )
    release_date = (data.get("release_date") or "").strip()
    if not release_date:
        raise TMDBError(
            f"TMDB movie {tmdb_id} has no release_date — refusing to ingest."
        )
    crew = data.get("credits", {}).get("crew", [])
    directors = [c["name"] for c in crew if c.get("job") == "Director"]
    countries = [
        c["name"] for c in data.get("production_countries", []) if c.get("name")
    ]
    wikidata_id = (data.get("external_ids", {}).get("wikidata_id") or "").strip()
    rt_slug = wikidata.rotten_tomatoes_slug(wikidata_id)
    fields = {
        "title": data.get("title") or data.get("original_title") or "",
        "alternate_title": data.get("original_title") or None,
        "director": ", ".join(directors) or None,
        "country": ", ".join(countries) or None,
        "release_date": date.fromisoformat(release_date),
        "poster_path": data.get("poster_path") or None,
        "wikidata_id": wikidata_id or None,
        "overview": (data.get("overview") or "").strip(),
        "tmdb_synced_at": timezone.now(),
    }
    # Only when TMDB actually answered about images. A reply with no images
    # block (a partial response) must not wipe the stills a film already has,
    # nor mark a never-asked film as having none.
    # Likewise the Rotten Tomatoes slug: None means the Wikidata lookup failed,
    # not that there is no slug, so whatever the film holds is kept.
    if rt_slug is not None:
        fields["rt_slug"] = rt_slug or None
    if isinstance(data.get("images"), dict):
        fields["backdrops"] = pick_backdrops(data["images"])
    # And the running time: TMDB answers 0 or nothing for a film it has no
    # length for, which is "not known", not "no minutes" — a stored one stays.
    runtime = _minutes(data.get("runtime"))
    if runtime:
        fields["runtime"] = runtime
    film, created = Film.objects.update_or_create(tmdb_id=data["id"], defaults=fields)
    return film, created
