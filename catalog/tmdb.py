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


def sync_film(tmdb_id):
    """Fetch a movie from TMDB and create/update the matching Film.

    Hard-fails if TMDB has no release date (our ingestion rule). Sets
    tmdb_synced_at to now (UTC). Returns (film, created).
    """
    data = _get(f"/movie/{tmdb_id}", append_to_response="credits,external_ids")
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
    film, created = Film.objects.update_or_create(
        tmdb_id=data["id"],
        defaults={
            "title": data.get("title") or data.get("original_title") or "",
            "alternate_title": data.get("original_title") or None,
            "director": ", ".join(directors) or None,
            "country": ", ".join(countries) or None,
            "release_date": date.fromisoformat(release_date),
            "poster_path": data.get("poster_path") or None,
            "wikidata_id": wikidata_id or None,
            "rt_slug": rt_slug or None,
            "overview": (data.get("overview") or "").strip(),
            "tmdb_synced_at": timezone.now(),
        },
    )
    return film, created
