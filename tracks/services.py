"""The single write path for Tracks.

Every mutation goes through here so the per-user / per-track caps, slug minting,
film resolution and the activity-feed emits live in ONE place rather than being
re-implemented per view. Mirrors the role ``scoring/mutations.py`` plays for
scores and ``campaigns/services.py`` for campaigns.

Caps are ``ops.Setting`` values enforced in application code (row-locked), never
DB constraints — a per-user row-count cap can't be expressed as a column
constraint, exactly as documented for campaigns.
"""

from django.contrib.auth import get_user_model
from django.db import transaction

from catalog.models import Film
from ops.models import Setting

from .models import Track, TrackFilm

# Setting keys (seeded by tracks/0002, registered in ops/config_manifest.py).
MAX_TRACKS_KEY = "tracks_max_per_user"
MAX_FILMS_KEY = "track_max_films"
DEFAULT_MAX_TRACKS = 20
DEFAULT_MAX_FILMS = 250


class TrackError(Exception):
    """A cap was hit or the request was invalid — surfaced to the user."""


def _setting_int(key, default):
    """An int ops.Setting with a code fallback (same helper shape as campaigns)."""
    try:
        return int(Setting.get(key, default) or default)
    except (ValueError, TypeError):
        return default


def _max_tracks_per_user():
    return _setting_int(MAX_TRACKS_KEY, DEFAULT_MAX_TRACKS)


def _max_films_per_track():
    return _setting_int(MAX_FILMS_KEY, DEFAULT_MAX_FILMS)


@transaction.atomic
def create_track(user, title, description="", is_ranked=False, is_public=True):
    """Create a Track, enforcing the per-user cap under a row lock so two
    concurrent creates can't both slip past it."""
    title = (title or "").strip()
    if not title:
        raise TrackError("A track needs a title.")
    # Lock the owner row so the count below can't race.
    get_user_model().objects.select_for_update().get(pk=user.pk)
    cap = _max_tracks_per_user()
    if Track.objects.filter(user=user).count() >= cap:
        raise TrackError(f"You can have at most {cap} tracks. Delete one first.")
    track = Track.objects.create(
        user=user,
        title=title,
        description=(description or "").strip(),
        is_ranked=is_ranked,
        is_public=is_public,
    )
    from . import tracking

    tracking.on_track_created(track)
    return track


def resolve_film(tmdb_id):
    """The Film row for a TMDB id, creating it if this is the first time anyone
    has referenced it. Uses the same ``sync_film`` path as campaign enactment, so
    a film keeps ONE stable PK whether it arrived via the canon or via a Track.

    Always returns a ``Film`` (never the ``(film, created)`` tuple ``sync_film``
    hands back) so callers get one consistent type.
    """
    from catalog.tmdb import sync_film

    existing = Film.objects.filter(tmdb_id=tmdb_id).first()
    if existing:
        return existing
    film, _created = sync_film(tmdb_id)
    return film


@transaction.atomic
def add_film(track, film=None, tmdb_id=None, note=""):
    """Add a film to a Track (idempotent). Pass a ``Film`` or a ``tmdb_id`` —
    a film that isn't in the DB yet is resolved from TMDB first."""
    if film is None:
        if tmdb_id is None:
            raise TrackError("Pass a film or a tmdb_id.")
        film = resolve_film(tmdb_id)
    if film is None:
        raise TrackError("That film could not be found on TMDB.")
    # Re-read under the lock: the owner may have changed the track's own ceiling
    # between this request being built and it landing here.
    locked = Track.objects.select_for_update().get(pk=track.pk)
    existing = TrackFilm.objects.filter(track=track, film=film).first()
    if existing:
        return existing
    cap = _max_films_per_track()
    count = TrackFilm.objects.filter(track=track).count()
    if count >= cap:
        raise TrackError(f"A track can hold at most {cap} films.")
    # The member's own limit for this track, when they set one.
    own = locked.max_films
    if own and count >= own:
        raise TrackError(
            f"This track is limited to {own} film{'' if own == 1 else 's'}. "
            "Raise the limit in the track's settings, or remove one first."
        )
    return TrackFilm.objects.create(
        track=track, film=film, position=count, note=(note or "").strip()
    )


@transaction.atomic
def remove_film(track, film):
    """Remove a film from a Track and close the gap in the ordering."""
    TrackFilm.objects.filter(track=track, film=film).delete()
    _renumber(track)


@transaction.atomic
def reorder(track, film_ids):
    """Set the Track's order to exactly ``film_ids`` (a list of Film ids, first
    to last). Ids not in the track are ignored; entries the caller omitted keep
    their relative order after the ones given."""
    entries = {e.film_id: e for e in TrackFilm.objects.filter(track=track)}
    pos = 0
    for fid in film_ids:
        e = entries.pop(fid, None)
        if e is None:
            continue
        e.position = pos
        e.save(update_fields=["position"])
        pos += 1
    for e in sorted(entries.values(), key=lambda x: (x.position, x.id)):
        e.position = pos
        e.save(update_fields=["position"])
        pos += 1


@transaction.atomic
def reorder_tracks(user, slugs):
    """Set this member's own top-down order of their tracks to exactly ``slugs``
    (first to last). Slugs that aren't theirs are ignored, and any track the
    caller left out keeps its relative order after the ones given — so a client
    working from a stale page can't silently drop a track it never knew about.
    """
    tracks = {t.slug: t for t in Track.objects.filter(user=user)}
    pos = 0
    for slug in slugs:
        t = tracks.pop(slug, None)
        if t is None:
            continue
        if t.position != pos:
            t.position = pos
            t.save(update_fields=["position"])
        pos += 1
    for t in sorted(
        tracks.values(), key=lambda x: (x.position, -x.created_at.timestamp())
    ):
        if t.position != pos:
            t.position = pos
            t.save(update_fields=["position"])
        pos += 1


def _renumber(track):
    """Compact positions to 0..n-1 so there are never gaps."""
    for i, e in enumerate(
        TrackFilm.objects.filter(track=track).order_by("position", "id")
    ):
        if e.position != i:
            e.position = i
            e.save(update_fields=["position"])


@transaction.atomic
def delete_track(track):
    """Delete a Track. Its films are untouched — we never delete films."""
    from . import tracking

    tracking.on_track_deleted(track)
    track.delete()
