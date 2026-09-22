"""JSON endpoints for Tracks — the member-facing CRUD behind the /home-preview
Tracks tab. All member-only (the default-deny middleware handles auth) and all
owner-scoped: a member can only read/write their own tracks here.

Every mutation delegates to ``tracks.services``, the single write path, so caps,
slug minting, TMDB resolution and the activity-feed emit stay in one place.
"""

import json

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET, require_POST

from catalog import tmdb
from catalog.models import Film

from . import services
from .models import Track, TrackFilm

# Autocomplete guard rails: ignore trivially short queries and never hand back
# more than a short menu's worth of results.
_MIN_QUERY = 2
_MAX_RESULTS = 8
_POSTER = "https://image.tmdb.org/t/p/w92"


def _film_payload(entry):
    """One TrackFilm rendered for the client."""
    f = entry.film
    return {
        "film_id": f.pk,
        "tmdb_id": f.tmdb_id,
        "title": f.title,
        "year": f.release_date.year if f.release_date else None,
        "director": f.director or "",
        "poster": f.poster_url or "",
        "note": entry.note,
        "checked": entry.checked,
    }


def _track_payload(track):
    return {
        "slug": track.slug,
        "title": track.title,
        "description": track.description,
        "is_ranked": track.is_ranked,
        "is_public": track.is_public,
        "hide_description": track.hide_description,
        "hide_notes": track.hide_notes,
        "max_films": track.max_films,
        "icon": track.icon,
        "films": [
            _film_payload(e)
            for e in track.entries.select_related("film").order_by("position", "id")
        ],
    }


def _parse(request):
    try:
        return json.loads(request.body.decode() or "{}")
    except (ValueError, UnicodeDecodeError):
        return None


def _entry(track, film_id):
    return get_object_or_404(TrackFilm, track=track, film_id=film_id)


def _own(request, slug):
    return get_object_or_404(Track, slug=slug, user=request.user)


@login_required
@require_GET
def film_search(request):
    """Live TMDB autocomplete for the add-a-film box. Read-only — nothing is
    ingested here; a picked film is created only when it's actually added."""
    q = (request.GET.get("q") or "").strip()
    if len(q) < _MIN_QUERY:
        return JsonResponse({"ok": True, "results": []})
    try:
        hits = tmdb.search_movie(q)
    except Exception:
        return JsonResponse({"ok": False, "error": "search_failed"}, status=502)
    results = []
    for h in hits[:_MAX_RESULTS]:
        date = h.get("release_date") or ""
        results.append(
            {
                "tmdb_id": h.get("id"),
                "title": h.get("title") or "",
                "year": date[:4] or None,
                "poster": (_POSTER + h["poster_path"]) if h.get("poster_path") else "",
            }
        )
    return JsonResponse({"ok": True, "results": results})


@login_required
@require_POST
def track_create(request):
    data = _parse(request) or {}
    try:
        track = services.create_track(request.user, data.get("title") or "New track")
    except services.TrackError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse({"ok": True, "track": _track_payload(track)})


@login_required
@require_GET
def track_detail(request, slug):
    return JsonResponse({"ok": True, "track": _track_payload(_own(request, slug))})


@login_required
@require_POST
def track_save(request, slug):
    """Update the track's own fields (never its films — those have their own
    endpoints so inline edits don't have to round-trip the whole list)."""
    track = _own(request, slug)
    data = _parse(request)
    if data is None:
        return JsonResponse({"ok": False, "error": "bad_request"}, status=400)
    if "title" in data:
        title = str(data.get("title") or "").strip()
        if not title:
            return JsonResponse({"ok": False, "error": "Needs a title."}, status=400)
        track.title = title[:120]
    if "description" in data:
        track.description = str(data.get("description") or "").strip()
    if "is_ranked" in data:
        track.is_ranked = bool(data.get("is_ranked"))
    if "is_public" in data:
        track.is_public = bool(data.get("is_public"))
    if "hide_description" in data:
        track.hide_description = bool(data.get("hide_description"))
    if "hide_notes" in data:
        track.hide_notes = bool(data.get("hide_notes"))
    if "max_films" in data:
        raw = data.get("max_films")
        # NB `raw is False`, not `raw in (..., False)` — 0 == False in Python,
        # so a membership test would read a limit of 0 as "turn it off" and
        # silently drop the limit instead of refusing the number.
        if raw is None or raw == "" or raw is False:
            track.max_films = None  # the member turned the limit off
        else:
            try:
                want = int(raw)
            except (TypeError, ValueError):
                return JsonResponse(
                    {"ok": False, "error": "That limit isn't a number."}, status=400
                )
            if want < 1:
                return JsonResponse(
                    {"ok": False, "error": "A limit has to be at least 1."}, status=400
                )
            # Never let a per-track ceiling exceed the site-wide cap.
            track.max_films = min(want, services._max_films_per_track())
    if "icon" in data:
        from .icons import ICONS

        want = str(data.get("icon") or "")
        if want in ICONS:  # never store an arbitrary string
            track.icon = want
    # The slug is the permalink and is never regenerated from a renamed title.
    track.save(
        update_fields=[
            "title",
            "description",
            "is_ranked",
            "is_public",
            "hide_description",
            "hide_notes",
            "icon",
            "max_films",
        ]
    )
    return JsonResponse({"ok": True, "track": _track_payload(track)})


@login_required
@require_POST
def track_delete(request, slug):
    services.delete_track(_own(request, slug))
    return JsonResponse({"ok": True})


@login_required
@require_POST
def film_add(request, slug):
    """Add one film. A film we've never seen is ingested from TMDB here, with
    full metadata, via the same path campaign enactment uses."""
    track = _own(request, slug)
    data = _parse(request) or {}
    # The autocomplete knows a TMDB id; the film modal knows our own Film pk.
    # Either identifies the film, and add_film is idempotent whichever arrives.
    film = None
    if data.get("film_id") is not None:
        film = Film.objects.filter(pk=data.get("film_id")).first()
        if film is None:
            return JsonResponse(
                {"ok": False, "error": "That film couldn't be found."}, status=404
            )
    try:
        entry = services.add_film(
            track,
            film=film,
            tmdb_id=None if film else data.get("tmdb_id"),
            note=data.get("note") or "",
        )
    except services.TrackError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    except Exception:
        return JsonResponse(
            {"ok": False, "error": "That film couldn't be added."}, status=400
        )
    return JsonResponse(
        {"ok": True, "film": _film_payload(entry), "count": track.entries.count()}
    )


@login_required
@require_POST
def film_remove(request, slug):
    track = _own(request, slug)
    data = _parse(request) or {}
    entry = _entry(track, data.get("film_id"))
    services.remove_film(track, entry.film)
    return JsonResponse({"ok": True, "count": track.entries.count()})


@login_required
@require_POST
def film_move(request, slug):
    """Nudge a film up or down one place; positions stay compacted 0..n-1."""
    track = _own(request, slug)
    data = _parse(request) or {}
    entry = _entry(track, data.get("film_id"))
    delta = 1 if int(data.get("delta") or 0) > 0 else -1
    order = list(
        track.entries.order_by("position", "id").values_list("film_id", flat=True)
    )
    i = order.index(entry.film_id)
    j = i + delta
    if 0 <= j < len(order):
        order[i], order[j] = order[j], order[i]
        services.reorder(track, order)
    return JsonResponse({"ok": True, "order": order})


@login_required
@require_GET
def tracks_for_film(request, film_id):
    """My tracks, each flagged with whether it already holds this film — what
    the film modal's "Add to Track" picker is built from. Read-only, and scoped
    to the viewer: a track list is not public."""
    film = get_object_or_404(Film, pk=film_id)
    holding = set(
        TrackFilm.objects.filter(track__user=request.user, film=film).values_list(
            "track_id", flat=True
        )
    )
    return JsonResponse(
        {
            "ok": True,
            "tracks": [
                {"slug": t.slug, "title": t.title, "has": t.pk in holding}
                for t in Track.objects.filter(user=request.user)
            ],
        }
    )


@login_required
@require_POST
def film_reorder(request, slug):
    """Set the track's whole order at once — what a drag/drop produces, where a
    row can land any distance from where it started (film_move only ever swaps
    one place). Ids that aren't in the track are ignored by services.reorder."""
    track = _own(request, slug)
    data = _parse(request) or {}
    ids = data.get("film_ids")
    if not isinstance(ids, list):
        return JsonResponse({"ok": False, "error": "bad_request"}, status=400)
    try:
        clean = [int(raw) for raw in ids]
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "bad_request"}, status=400)
    services.reorder(track, clean)
    return JsonResponse({"ok": True})


@login_required
@require_POST
def tracks_reorder(request):
    """Set the member's own top-down order of their whole track list — what
    dragging the collapsed tracks around produces. Not scoped to one track, so
    it takes no slug in the path; the body carries every slug in its new order.
    """
    data = _parse(request) or {}
    slugs = data.get("slugs")
    if not isinstance(slugs, list) or not all(isinstance(x, str) for x in slugs):
        return JsonResponse({"ok": False, "error": "bad_request"}, status=400)
    services.reorder_tracks(request.user, slugs)
    return JsonResponse({"ok": True})


@login_required
@require_POST
def film_check(request, slug):
    """Tick / untick a film. Deliberately does NOT remove it from the track."""
    track = _own(request, slug)
    data = _parse(request) or {}
    entry = _entry(track, data.get("film_id"))
    entry.checked = bool(data.get("checked"))
    entry.save(update_fields=["checked"])
    return JsonResponse({"ok": True, "checked": entry.checked})


@login_required
@require_POST
def film_note(request, slug):
    track = _own(request, slug)
    data = _parse(request) or {}
    entry = _entry(track, data.get("film_id"))
    entry.note = str(data.get("note") or "").strip()[:280]
    entry.save(update_fields=["note"])
    return JsonResponse({"ok": True, "note": entry.note})
