import json
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal

from allauth.socialaccount.models import SocialAccount
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db.models import Avg, Count, F
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.utils.text import slugify
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from django_countries import countries

from accounts import avatars, companion
from accounts.bands import RATING_BANDS, band_index
from accounts.card import _count, render_card, render_instagram_card
from accounts.models import (
    IMDB_NAME_ID_RE,
    LETTERBOXD_USERNAME_RE,
    MIN_BIRTH_YEAR,
    PROFILE_SLUG_MAX,
    PROFILE_SLUG_MIN,
    TWITTER_HANDLE_RE,
    Goal,
    LetterboxdConnection,
    LetterboxdImport,
    Moment,
    TasteAnswer,
    TasteQuestion,
    UserFilm,
    validate_profile_slug,
)
from catalog.guide_explorer import guide_box
from catalog.models import Collection, CollectionFilm, Film
from catalog.tmdb import (
    movie_basics,
    person_imdb_id,
    search_movie,
    search_person,
)
from scoring.models import UserScore
from scoring.scoring import (
    catalog_index,
    catalog_stats,
    fmt_points,
    get_canon_index,
    simulator_data,
    user_score,
)
from scoring.timeline import user_timeline

# Social providers CineBrats supports, in display order.
SOCIAL_PROVIDERS = [("google", "Google"), ("apple", "Apple")]

# Minimum age to record a birth year on the profile (used to bound the input).
MIN_AGE = 13


@login_required
@require_POST
def onboarding_dismiss(request):
    """Close the welcome toast for good: mark it dismissed (state 3, terminal — the
    toast no longer renders). Driven by the X on the state-2 welcome toast."""
    request.user.onboarding_state = 3
    request.user.save(update_fields=["onboarding_state"])
    if request.headers.get("x-requested-with"):
        return JsonResponse({"ok": True})
    return redirect(request.POST.get("next") or "/")


# The member-page tabs whose explainer note can be dismissed. Kept here rather
# than in the template so the endpoint can refuse anything else — the key is
# client-supplied and goes straight into a stored list.
TAB_NOTE_KEYS = ("activity", "film-log", "taste", "tracks", "canon", "badges")


@login_required
@require_POST
def tab_note_dismiss(request):
    """Put one tab's explainer note away for good. Stored on the user, so it
    stays dismissed on every device; /settings can clear the whole set."""
    key = (request.POST.get("key") or "").strip()
    if key not in TAB_NOTE_KEYS:
        return JsonResponse({"ok": False, "error": "unknown_tab"}, status=400)
    seen = list(request.user.dismissed_tab_notes or [])
    if key not in seen:
        seen.append(key)
        request.user.dismissed_tab_notes = seen
        request.user.save(update_fields=["dismissed_tab_notes"])
    return JsonResponse({"ok": True})


@login_required
@require_POST
def beta_notice_dismiss(request):
    """Dismiss the persistent "early beta" notice for good (stored on the user, so
    it stays dismissed on every device)."""
    request.user.beta_notice_dismissed = True
    request.user.save(update_fields=["beta_notice_dismissed"])
    return JsonResponse({"ok": True})


# --- Data Import: Letterboxd -------------------------------------------------
# See accounts.letterboxd for the parsing/matching/write-path logic. Runs on a
# daemon thread; these views only start it and let /settings poll it.

MAX_LETTERBOXD_UPLOAD_BYTES = 25 * 1024 * 1024  # a diary this size is enormous already


@login_required
@require_POST
def letterboxd_import_preview(request):
    """The lists inside an uploaded export, so the import-settings modal can
    offer them one by one. Read-only: it parses and answers, it never starts an
    import or stores the archive. The file is uploaded a second time by the
    real start call — a zip this size is cheap next to making the member wait
    for a parse they cannot see."""
    from accounts.letterboxd import LetterboxdImportError, parse_lists

    upload = request.FILES.get("file")
    if not upload:
        return JsonResponse({"ok": False, "error": "No file was uploaded."}, status=400)
    if upload.size > MAX_LETTERBOXD_UPLOAD_BYTES:
        return JsonResponse(
            {"ok": False, "error": "That file is too large."}, status=400
        )
    try:
        lists = parse_lists(upload.read())
    except LetterboxdImportError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    return JsonResponse(
        {
            "ok": True,
            "lists": [{"title": x["title"], "count": len(x["films"])} for x in lists],
        }
    )


@login_required
@require_POST
def letterboxd_import_start(request):
    """Kick off a Letterboxd import from an uploaded export zip. One run at a
    time per member — starting a new one while another is still going isn't
    allowed, so progress is never split across two rows."""
    from accounts.letterboxd import (
        LetterboxdImportError,
        normalize_import_options,
        normalize_rating_map,
        parse_export,
        start_import,
    )

    if LetterboxdImport.objects.filter(
        user=request.user, status=LetterboxdImport.Status.RUNNING
    ).exists():
        return JsonResponse(
            {"ok": False, "error": "An import is already running."}, status=409
        )

    upload = request.FILES.get("file")
    if not upload:
        return JsonResponse({"ok": False, "error": "No file was uploaded."}, status=400)
    if upload.size > MAX_LETTERBOXD_UPLOAD_BYTES:
        return JsonResponse(
            {"ok": False, "error": "That file is too large."}, status=400
        )

    zip_bytes = upload.read()
    try:
        parse_export(zip_bytes)  # fail fast, synchronously, before starting a thread
    except LetterboxdImportError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    rating_map = normalize_rating_map(request.POST.get("rating_map"))
    # Absent (the onboarding wizard never sends them) → the defaults: the whole
    # export, with nothing already in CineBrats overwritten.
    options = normalize_import_options(request.POST.get("options"))
    row = start_import(request.user, zip_bytes, rating_map, options=options)
    return JsonResponse({"ok": True, "import_id": row.pk})


@login_required
@require_GET
def letterboxd_import_status(request, pk):
    """Polled by the progress modal."""
    row = get_object_or_404(LetterboxdImport, pk=pk, user=request.user)
    # Once the run is done, hand back the live Cinephilia Score it produced —
    # only then, so the poll stays cheap while it's running.
    score = pct = standing = None
    if row.status == LetterboxdImport.Status.COMPLETED:
        from scoring.scoring import user_standing

        standing = user_standing(request.user)
        score, pct = standing["score"], f"{standing['pct']}%"
    return JsonResponse(
        {
            "ok": True,
            "status": row.status,
            "score": score,
            "pct": pct,
            "standing": standing,
            "step": row.step,
            "total": row.total,
            "processed": row.processed,
            "imported": row.imported,
            "skipped": row.skipped,
            "no_rating": row.no_rating,
            "unresolved": row.unresolved,
            "lists_total": row.lists_total,
            "lists_processed": row.lists_processed,
            "lists_imported": row.lists_imported,
            "error": row.error,
            "started_at": row.started_at.isoformat() if row.started_at else None,
        }
    )


# --- Letterboxd sync ----------------------------------------------------------
# See accounts.letterboxd_sync. Connect reads the feed once and syncs inline;
# the hourly sync_letterboxd job keeps it current after that.

_LB_CONNECTS_PER_HOUR = 10
_LB_CARD = "/settings/#data-import"


def _wants_json(request):
    return request.headers.get("x-requested-with") == "XMLHttpRequest"


def _lb_answer(request, ok, message, status=200, **extra):
    """JSON for the card's script (which reloads onto the card and toasts the
    message itself), a flash and a redirect for a plain form post."""
    if _wants_json(request):
        return JsonResponse({"ok": ok, "message": message, **extra}, status=status)
    (messages.success if ok else messages.error)(request, message)
    return redirect(_LB_CARD)


def _synced_sentence(result):
    n = len(result.logged)
    if n == 0 and result.complete:
        return "Connected. Everything in your Letterboxd diary was already here."
    said = f"Connected. Logged {n:,} film{'' if n == 1 else 's'} from your Letterboxd"
    return said + (
        ", and the rest will follow within the hour." if not result.complete else "."
    )


@login_required
@require_POST
def letterboxd_connect(request):
    from accounts.letterboxd_sync import ConnectError, connect

    key = f"lb-connect:{request.user.pk}"
    tries = cache.get(key, 0)
    if tries >= _LB_CONNECTS_PER_HOUR:
        return _lb_answer(
            request, False, "Too many tries. Give it an hour.", status=429
        )
    cache.set(key, tries + 1, 3600)
    try:
        conn, result = connect(request.user, request.POST.get("username"))
    except ConnectError as exc:
        return _lb_answer(request, False, str(exc), status=400)
    return _lb_answer(
        request,
        True,
        _synced_sentence(result),
        username=conn.username,
        logged=len(result.logged),
    )


@login_required
@require_POST
def letterboxd_disconnect(request):
    from accounts.letterboxd_sync import disconnect

    disconnect(request.user)
    return _lb_answer(request, True, "Disconnected from Letterboxd.")


# --- allauth's own pages ------------------------------------------------------
# Sign-in is Google, Apple or an email link; there are no passwords, emails to
# manage or account connections to edit, so allauth's stock pages (unstyled,
# and offering exactly those) are never somewhere to land. Each is sent on:
# a member to their page, anyone else to /welcome/, where the sign-in buttons
# are. The one form that still matters, logging out, keeps its POST.


def allauth_page(request, say=""):
    if request.method == "POST" and request.path == reverse("account_logout"):
        from allauth.account.views import logout

        return logout(request)
    if say:
        messages.info(request, say)
    return redirect("my_profile" if request.user.is_authenticated else "welcome")


# --- My Top Ten (profile favorites) ----------------------------------------
# fav_films is stored positionally: index i == rank i+1, None for an empty slot.
# TMDB-id-only (no metadata persisted); the display is hydrated live + cached.
TOP_TEN = 10


def _fav_slots(user):
    """The user's fav_films padded to a fixed TOP_TEN-length list of ids/None."""
    raw = list(user.fav_films or [])
    return (raw + [None] * TOP_TEN)[:TOP_TEN]


def _fav_save(user, slots):
    """Persist a TOP_TEN-length slot list, trimming trailing empties for tidiness."""
    while slots and slots[-1] is None:
        slots.pop()
    user.fav_films = slots
    user.save(update_fields=["fav_films"])


def _top_ten_complete(user):
    """True once all TOP_TEN slots hold a film."""
    return len([f for f in (user.fav_films or []) if f]) >= TOP_TEN


@login_required
@require_GET
def favorites_search(request):
    """TMDB movie lookup for the Top Ten editor. Returns trimmed results, flagging
    any film already held in another Top Ten slot (so it can't be double-added)."""
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"results": []})
    try:
        pos = int(request.GET.get("pos") or 0)
    except (TypeError, ValueError):
        pos = 0
    slots = _fav_slots(request.user)
    used = {v for i, v in enumerate(slots) if v and i != pos - 1}
    try:
        raw = search_movie(q)
    except Exception:
        return JsonResponse({"results": []})
    results = []
    for m in raw[:12]:
        tid = m.get("id")
        if not tid:
            continue
        poster = m.get("poster_path")
        results.append(
            {
                "tmdb_id": tid,
                "title": m.get("title") or m.get("original_title") or "",
                "year": (m.get("release_date") or "")[:4],
                "poster_url": f"https://image.tmdb.org/t/p/w92{poster}"
                if poster
                else "",
                "in_top": tid in used,
            }
        )
    return JsonResponse({"results": results})


@login_required
@require_POST
def favorites_set(request):
    """Place a film into one Top Ten slot (1..TOP_TEN). Rejects a film that's
    already in a different slot, so the same film can't appear twice."""
    try:
        pos = int(request.POST.get("position", ""))
        tmdb_id = int(request.POST.get("tmdb_id", ""))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "bad_input"}, status=400)
    if not (1 <= pos <= TOP_TEN):
        return JsonResponse({"ok": False, "error": "bad_position"}, status=400)
    slots = _fav_slots(request.user)
    for i, v in enumerate(slots):
        if v == tmdb_id and i != pos - 1:
            return JsonResponse(
                {"ok": False, "error": "duplicate", "at": i + 1}, status=409
            )
    basics = movie_basics(tmdb_id)  # resolves + caches; None => unusable id
    if not basics:
        return JsonResponse({"ok": False, "error": "unresolved"}, status=404)
    slots[pos - 1] = tmdb_id
    _fav_save(request.user, slots)
    return JsonResponse(
        {
            "ok": True,
            "position": pos,
            "film": basics,
            "top_ten_complete": _top_ten_complete(request.user),
        }
    )


@login_required
@require_POST
def favorites_clear(request):
    """Empty one Top Ten slot."""
    try:
        pos = int(request.POST.get("position", ""))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "bad_input"}, status=400)
    if not (1 <= pos <= TOP_TEN):
        return JsonResponse({"ok": False, "error": "bad_position"}, status=400)
    slots = _fav_slots(request.user)
    slots[pos - 1] = None
    _fav_save(request.user, slots)
    return JsonResponse(
        {
            "ok": True,
            "position": pos,
            "top_ten_complete": _top_ten_complete(request.user),
        }
    )


# --- IMDb autocomplete (settings) ------------------------------------------
@login_required
@require_GET
def person_search(request):
    """TMDB person lookup for the settings IMDb field. Returns name + known-for
    + TMDB id; the IMDb id (``nm…``) is resolved on pick via ``person_imdb``."""
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"results": []})
    try:
        raw = search_person(q)
    except Exception:
        return JsonResponse({"results": []})
    results = []
    for p in raw[:8]:
        pid = p.get("id")
        if not pid:
            continue
        known = [k.get("title") or k.get("name") for k in (p.get("known_for") or [])]
        known = [k for k in known if k][:2]
        profile_path = p.get("profile_path")
        results.append(
            {
                "tmdb_id": pid,
                "name": p.get("name") or "",
                "known_for": ", ".join(known),
                "img": f"https://image.tmdb.org/t/p/w45{profile_path}"
                if profile_path
                else "",
            }
        )
    return JsonResponse({"results": results})


@login_required
@require_GET
def person_imdb(request):
    """Resolve a chosen TMDB person id to their IMDb name id (``nm…``)."""
    try:
        pid = int(request.GET.get("tmdb_id") or "")
    except (TypeError, ValueError):
        return JsonResponse({"ok": False}, status=400)
    imdb = person_imdb_id(pid)
    if not imdb:
        return JsonResponse({"ok": False, "error": "no_imdb"}, status=404)
    return JsonResponse({"ok": True, "imdb_id": imdb})


PROFILE_HEADER_DEFAULT = "A Record of My Cinephilia"


# "All films watched" grouped into resonance bands (high → low). The bands
# themselves — name, printed range, and bounds — live in ``accounts.bands``,
# because /logger's edit-mode RATED filter groups by exactly the same bands
# and the two must not be able to drift. Only the colours are this page's own:
# Deep is white; the other three share one off-white, differentiated by a
# subtle tile pattern.
_BAND_SKINS = [
    ("#eee4c7", "#1a1712", "#d8ca9e", "cross"),
    ("#f2f0ea", "#1a1712", "#d3d0ca", "grid"),
    ("#f2f0ea", "#1a1712", "#d3d0ca", "hatch"),
    ("#f2f0ea", "#1a1712", "#d3d0ca", "dots"),
]
# (lo, hi, phrase, range, tile_bg, text, bed, pattern)
_RATING_BANDS = [band + skin for band, skin in zip(RATING_BANDS, _BAND_SKINS)]


def _enrich_timeline_films(rows, user):
    """Attach each shown film subject's film-modal payload to the timeline rows so
    a click on a timeline film opens the shared film modal (never TMDB). Only the
    ≤3 shown items per row can be films; the "and N more" list stays plain text.
    One batched read for the films + one for their collections."""
    from catalog.views import _logger_collections, _modal_payload
    from scoring.scoring import get_canon_index

    ids = {it["film_id"] for r in rows for it in r["items"] if it.get("film_id")}
    if not ids:
        return rows
    films = {f.id: f for f in Film.objects.filter(id__in=ids)}
    idx = get_canon_index()
    coll_map, _coll_ids = _logger_collections(list(ids))
    # _modal_payload carries no viewer state, so without this every timeline
    # film opened its modal reading "Log it" — on a page whose whole subject is
    # films the member has logged. One batched read for the ratings.
    seen = (
        dict(
            UserFilm.objects.filter(user=user, film_id__in=ids).values_list(
                "film_id", "rating"
            )
        )
        if getattr(user, "is_authenticated", False)
        else {}
    )
    for r in rows:
        for it in r["items"]:
            f = films.get(it.get("film_id"))
            if f:
                payload = _modal_payload(f, idx, coll_map)
                payload["seen"] = f.id in seen
                rating = seen.get(f.id)
                payload["rating"] = str(rating) if rating is not None else ""
                it["film"] = payload
    return rows


@login_required(login_url="/")
def my_profile(request):
    """/profile → the signed-in user's own public page at /<their-slug>."""
    return redirect("profile", slug=request.user.profile_slug)


# Recent Activity aggregates events newer than this so the feed stays "recent".
ACTIVITY_WINDOW_DAYS = 30
# Cap on how many members' rows the feed shows.
ACTIVITY_MAX_ROWS = 10


def _leaderboard_rows(top_n):
    """Leaderboard rows: the union of the top ``top_n`` by Cinephilia Score, by
    films watched, and by collections completed, ordered by score, each flagged
    for the score top-N so a no-JS render shows the right slice (the client toggle
    re-slices from the union for whichever metric is active)."""
    from collections import defaultdict
    from decimal import Decimal

    from scoring.models import UserScore
    from scoring.scoring import get_canon_index

    User = get_user_model()
    scores = dict(UserScore.objects.values_list("user_id", "total_score"))

    # Each member's seen film-ids in one pass (films count = len; also drives the
    # collections-completed check against the canon).
    seen_by_user = defaultdict(set)
    for uid, fid in UserFilm.objects.exclude(
        film__orphaned_via_campaign=True
    ).values_list("user_id", "film_id"):
        seen_by_user[uid].add(fid)

    idx = get_canon_index()
    coll_films = idx["coll_films"]  # {collection_id: set(film_ids)}

    def completed_for(seen):
        if not seen:
            return 0
        return sum(1 for cid, fids in coll_films.items() if fids and fids <= seen)

    rows = []
    for u in User.objects.filter(is_active=True):
        seen = seen_by_user.get(u.id, set())
        rows.append(
            {
                "name": u.profile_slug,
                "slug": u.profile_slug,
                "avatar": u.avatar,
                "score_display": fmt_points(scores.get(u.id, Decimal(0))),
                "score_value": float(scores.get(u.id, Decimal(0))),
                "films": len(seen),
                "collections": completed_for(seen),
            }
        )
    by_score = sorted(rows, key=lambda r: (-r["score_value"], r["name"].lower()))
    by_films = sorted(rows, key=lambda r: (-r["films"], r["name"].lower()))
    by_colls = sorted(rows, key=lambda r: (-r["collections"], r["name"].lower()))
    top_score_slugs = {r["slug"] for r in by_score[:top_n]}
    keep = (
        top_score_slugs
        | {r["slug"] for r in by_films[:top_n]}
        | {r["slug"] for r in by_colls[:top_n]}
    )
    return [
        dict(r, top_score=r["slug"] in top_score_slugs)
        for r in by_score
        if r["slug"] in keep
    ]


def _recent_activity():
    """Site-wide recent activity, one row per member, reverse-chronological.

    Aggregates every member's film-logged and collection-completed events inside
    the recent window into a single row — so one member's logging spree can't
    flood the feed — carrying the itemized film/collection names (for tooltips)
    and the member's cumulative score change across the window (score just before
    their first recent event → score after their last)."""
    from datetime import timedelta

    from scoring.models import ScoreEvent, ScoreEventItem

    cutoff = timezone.now() - timedelta(days=ACTIVITY_WINDOW_DAYS)
    items = (
        ScoreEventItem.objects.filter(
            created_at__gte=cutoff,
            event__kind__in=[
                ScoreEvent.Kind.FILM_LOGGED,
                ScoreEvent.Kind.COLLECTION_COMPLETED,
            ],
        )
        .select_related("event", "user", "event__film")
        .order_by("created_at", "id")
    )

    agg = {}
    for it in items:
        a = agg.get(it.user_id)
        if a is None:
            a = agg[it.user_id] = {
                "user": it.user,
                "films": [],
                "collections": [],
                "posters": [],  # first 3 logged films: {title, poster_url}
                "first": it,
                "last": it,
            }
        a["last"] = it
        if it.event.kind == ScoreEvent.Kind.FILM_LOGGED:
            title = it.event.detail.get("film") or "A film"
            a["films"].append(title)
            if len(a["posters"]) < 3:
                film = it.event.film
                a["posters"].append(
                    {"title": title, "poster_url": film.poster_url if film else ""}
                )
        else:
            a["collections"].append(it.event.detail.get("collection") or "A collection")

    rows = []
    for a in agg.values():
        u = a["user"]
        before = float(a["first"].total_after) - float(a["first"].points_delta)
        after = float(a["last"].total_after)
        rows.append(
            {
                "name": u.profile_slug,
                "slug": u.profile_slug,
                "avatar": u.avatar,
                "films": a["films"],
                "collections": a["collections"],
                "posters": a["posters"],
                "n_films": len(a["films"]),
                "n_collections": len(a["collections"]),
                "score_before": fmt_points(before),
                "score_after": fmt_points(after),
                "when": a["last"].created_at,
                # UTC calendar day of the latest event — the feed groups by this
                # (same UTC-day bucketing the profile timeline uses; localizing a
                # day bucket would shift the day for some viewers).
                "day": a["last"].created_at.date(),
            }
        )
    rows.sort(key=lambda r: r["when"], reverse=True)
    return rows[:ACTIVITY_MAX_ROWS]


@login_required
def community(request):
    """The Community page: a site-wide Recent Activity feed (one aggregated row
    per member, newest first), a Leaderboard of the top members with a
    client-side Score/Films toggle, and the Editorial Voting panel. TOP_N is
    tuned so the leaderboard's rows fill (via space-between) roughly the same
    height as the activity feed."""
    from campaigns.views import campaign_directory_rows
    from editorial.services import voting_panel

    TOP_N = 14
    ctx = {
        "rows": _leaderboard_rows(TOP_N),
        "top_n": TOP_N,
        "activity": _recent_activity(),
        "guide_suggest_slug": "suggest-new-collections",
        "campaign_dir": campaign_directory_rows(),
        "campaign_dir_per_page": 5,
    }
    ctx.update(voting_panel(request.user))
    return render(request, "community.html", ctx)


@require_GET
def profile_watch_guides(request, slug):
    """The Watch Guides explorer's data for one member's page: every guided
    canon film in release order, and which of them this member has seen.

    Readable by anyone who can read the page itself — a private profile
    answers its owner and 404s everyone else, as the page does."""
    from catalog.guide_explorer import explorer_payload

    User = get_user_model()
    profile = get_object_or_404(User, profile_slug=slug)
    if profile.profile_private and request.user.pk != profile.pk:
        raise Http404()
    seen_ids = set(
        UserFilm.objects.filter(user=profile).values_list("film_id", flat=True)
    )
    return JsonResponse(explorer_payload(seen_ids))


def profile_timeline(request, slug):
    """JSON page of the member's own score timeline (the "Load more" endpoint).

    The timeline lives on /settings, so it is the member's private record and
    nobody else's — a request for another member's slug 404s whether or not
    their profile is public.
    """
    from django.template.defaultfilters import date as date_filter

    User = get_user_model()
    profile = get_object_or_404(User, profile_slug=slug)
    if request.user.pk != profile.pk:
        raise Http404()
    try:
        page = int(request.GET.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    rows, has_more = user_timeline(profile, page=page)
    _enrich_timeline_films(rows, request.user)
    for r in rows:
        r["when"] = date_filter(r["when"], "M j, Y")
    return JsonResponse({"rows": rows, "has_more": has_more, "page": page})


# Bump when a card's figures or wording change: it is part of the cache key AND
# of the links to the PNGs, so neither our cache nor the edge serves an old one.
CARD_VERSION = 4


def _card_version(profile):
    """What a member's cards are keyed by — the design version and the moment
    their score last moved."""
    ver = (
        UserScore.objects.filter(user=profile)
        .values_list("updated_at", flat=True)
        .first()
    )
    return f"{CARD_VERSION}-{int(ver.timestamp() * 1000) if ver else 0}"


def _card_data(profile):
    """The figures the shareable score card shows — mirrors the profile page so
    the card and the page never disagree."""
    score, score_pct = user_score(profile)
    seen_ids = set(
        UserFilm.objects.filter(user=profile)
        .exclude(film__orphaned_via_campaign=True)
        .values_list("film_id", flat=True)
    )
    # Decade coverage is a share of the CANON: a film in no collection belongs
    # in neither the films seen nor the films there are to see.
    canon_ids = get_canon_index()["canon_film_ids"]
    film_years = dict(
        Film.objects.filter(id__in=canon_ids).values_list("id", "release_date__year")
    )
    total_by_decade = Counter((y // 10) * 10 for y in film_years.values() if y)
    seen_by_decade = Counter(
        (film_years[fid] // 10) * 10
        for fid in seen_ids & canon_ids
        if film_years.get(fid)
    )
    decades = []
    if total_by_decade:
        end = (timezone.now().year // 10) * 10
        for dec in range(min(total_by_decade), end + 1, 10):
            total = total_by_decade.get(dec, 0)
            decades.append(
                {
                    "pct": round(100 * seen_by_decade.get(dec, 0) / total)
                    if total
                    else None
                }
            )
    # collections fully seen (same rule as the profile: all members in seen_ids)
    members_by_col = defaultdict(set)
    for fid, cid in CollectionFilm.objects.values_list("film_id", "collection_id"):
        members_by_col[cid].add(fid)
    completed = sum(1 for ids in members_by_col.values() if ids and ids <= seen_ids)
    return {
        "name": profile.profile_slug,
        "score": fmt_points(score),
        "pct": round(score_pct),
        "films": len(seen_ids),
        "collections": completed,
        "slug": profile.profile_slug,
        "decades": decades,
    }


@require_GET
def profile_card(request, slug):
    """PNG score card for a profile's OG:image + the Share/download flow. Private
    profiles 404 for non-owners. Cached by the owner's score version, so it
    refreshes whenever their score changes but is otherwise free to serve."""
    User = get_user_model()
    profile = get_object_or_404(User, profile_slug=slug)
    if profile.profile_private and request.user.pk != profile.pk:
        raise Http404()
    key = f"pcard:{profile.pk}:{_card_version(profile)}"
    png = cache.get(key)
    if png is None:
        png = render_card(_card_data(profile))
        cache.set(key, png, 60 * 60 * 24 * 7)  # a week (key changes when score does)
    resp = HttpResponse(png, content_type="image/png")
    resp["Cache-Control"] = "public, max-age=86400"
    return resp


def _instagram_card_data(profile):
    """Figures for the Instagram share card. It reads "seen X of the Y greatest
    films", so BOTH are canon counts: a member's log also holds films in no
    collection, and counting those printed "1898 of the 1120"."""
    score, _pct = user_score(profile)
    canon_ids = get_canon_index()["canon_film_ids"]
    seen_ids = set(
        UserFilm.objects.filter(user=profile).values_list("film_id", flat=True)
    )
    return {
        "films": _count(len(seen_ids & canon_ids)),
        "canon_total": _count(len(canon_ids)),
        "score": fmt_points(score),
        "slug": profile.profile_slug,
    }


@require_GET
def profile_card_instagram(request, slug):
    """Portrait 1080x1350 Instagram share card. Private profiles 404 for
    non-owners. Cached by the owner's score version, like the OG card."""
    User = get_user_model()
    profile = get_object_or_404(User, profile_slug=slug)
    if profile.profile_private and request.user.pk != profile.pk:
        raise Http404()
    key = f"igcard:{profile.pk}:{_card_version(profile)}"
    png = cache.get(key)
    if png is None:
        png = render_instagram_card(_instagram_card_data(profile))
        cache.set(key, png, 60 * 60 * 24 * 7)  # a week (key changes when score does)
    resp = HttpResponse(png, content_type="image/png")
    resp["Cache-Control"] = "public, max-age=86400"
    return resp


# --- "About Me" settings ----------------------------------------------------
# Socials are stored as bare handles/ids. Accept either a bare handle or a
# pasted profile URL and reduce it to the identifier before validating.
def _normalize_twitter(v):
    v = (v or "").strip()
    if not v:
        return ""
    m = re.search(r"(?:twitter\.com|x\.com)/@?([A-Za-z0-9_]{1,15})", v, re.I)
    return m.group(1) if m else v.lstrip("@").strip("/")


def _normalize_letterboxd(v):
    v = (v or "").strip()
    if not v:
        return ""
    m = re.search(r"letterboxd\.com/@?([A-Za-z0-9]{1,32})", v, re.I)
    return m.group(1) if m else v.lstrip("@").strip("/")


def _normalize_imdb(v):
    v = (v or "").strip()
    if not v:
        return ""
    m = re.search(r"(nm\d{1,12})", v, re.I)
    return m.group(1).lower() if m else v


def _save_about(request, user, silent=False):
    """Validate + persist the About Me fields. Rejects the whole submission (no
    partial save) and flashes each problem if anything is invalid. Returns True
    on success, False if validation failed. ``silent`` suppresses the success
    flash (for the unified save, which flashes once for the whole page)."""
    errors = []
    # Birth year (optional). Lower bound + minimum-age ceiling.
    by_raw = (request.POST.get("birth_year") or "").strip()
    if by_raw:
        max_year = timezone.now().year - MIN_AGE
        try:
            by = int(by_raw)
        except ValueError:
            by = None
        if by is None or by < MIN_BIRTH_YEAR or by > max_year:
            errors.append("Enter a valid birth year.")
        else:
            user.birth_year = by
    else:
        user.birth_year = None
    # Country (2-letter ISO from the select; "" clears).
    code = (request.POST.get("country") or "").strip().upper()
    if code and code not in {c.code for c in countries}:
        errors.append("Choose a valid country.")
    else:
        user.country = code
    # Region (free text).
    user.region = (request.POST.get("region") or "").strip()[:100]
    # Socials: normalize a handle-or-URL, then validate the identifier.
    socials = [
        (
            "twitter_handle",
            _normalize_twitter(request.POST.get("twitter")),
            TWITTER_HANDLE_RE,
            "Twitter/X handle",
        ),
        (
            "letterboxd_username",
            _normalize_letterboxd(request.POST.get("letterboxd")),
            LETTERBOXD_USERNAME_RE,
            "Letterboxd username",
        ),
        (
            "imdb_id",
            _normalize_imdb(request.POST.get("imdb")),
            IMDB_NAME_ID_RE,
            "IMDb id (like nm0000093)",
        ),
    ]
    for field, value, validator, label in socials:
        if value:
            try:
                validator(value)
            except ValidationError:
                errors.append(f"Enter a valid {label}.")
                continue
        setattr(user, field, value)
    # Personal website — any URL, stored whole. Add a scheme if the user omitted
    # one so "example.com" is accepted.
    web = (request.POST.get("website") or "").strip()
    if web and "://" not in web:
        web = "https://" + web
    if web:
        try:
            URLValidator()(web)
        except ValidationError:
            errors.append("Enter a valid website URL.")
        else:
            user.website_url = web
    else:
        user.website_url = ""
    if errors:
        for e in errors:
            messages.error(request, e)
        return False
    user.save(
        update_fields=[
            "birth_year",
            "country",
            "region",
            "twitter_handle",
            "letterboxd_username",
            "imdb_id",
            "website_url",
        ]
    )
    if not silent:
        messages.success(request, "About Me updated.")
    return True


def _apply_username(request, user, fields):
    """Stage a username change onto ``user`` (the caller saves).

    The username IS the address of the member's public page, so it is only
    touched when it actually changed, and an invalid or already-taken one leaves
    the current address alone and flashes why — a member never silently loses
    their address, and never silently gets a different one than they typed. The
    /settings field checks this live as you type; this is the authoritative pass.

    Appends ``profile_slug`` to ``fields`` (the caller's ``update_fields`` list)
    when it changed. Returns False when the request asked for a username that
    could not be granted, so the caller can suppress its success flash.
    """
    wanted = (request.POST.get("profile_slug") or "").strip()
    if not wanted or slugify(wanted) == user.profile_slug:
        return True
    slug, err = validate_profile_slug(wanted, user=user)
    if err:
        messages.error(request, f"Username not changed — {err[0].lower()}{err[1:]}")
        return False
    user.profile_slug = slug
    fields.append("profile_slug")
    return True


def tracking_group_feed(request, key):
    """The "Load more" endpoint for one tracking sub-box: the next page (10) of
    that group's activity, rendered, to append client-side."""

    from tracking.registry import group_page

    rows, has_more = group_page(request.user, key, request.GET.get("page", 1))
    html = render_to_string(
        "partials/_tracker_events.html", {"tracker_events": rows}, request=request
    )
    return JsonResponse({"html": html, "has_more": has_more})


@login_required(login_url="/")
@require_GET
def username_check(request):
    """Is this username free? JSON for the /settings username field's live check.

    Returns the NORMALIZED slug alongside the verdict, so the field can show the
    member the address they would actually get ("Jon Powers!" → jon-powers) rather
    than rewriting their typing after they save.
    """
    slug, err = validate_profile_slug(
        request.GET.get("username", ""), user=request.user
    )
    return JsonResponse(
        {
            "ok": err is None,
            "slug": slug,
            "error": err or "",
            "current": slug == request.user.profile_slug,
        }
    )


@login_required(login_url="/")
def account_settings(request):
    """/settings — account-level preferences. One page, several small forms
    distinguished by a hidden ``form`` field."""
    user = request.user
    if request.method == "POST":
        which = request.POST.get("form")
        if which == "profile":
            # One Save button covers name + About Me details + profile questions
            # + profile header. Each part persists its own fields; a single
            # success flash stands in for the whole page (About Me flashes its
            # own errors and, when invalid, suppresses the success below).
            field = user._meta.get_field("profile_header")
            user.profile_header = request.POST.get("profile_header", "").strip()[
                : field.max_length
            ]
            # About Me blurb. Truncated server-side as well as by the input's
            # maxlength, so a crafted POST can't overflow the card.
            user.bio = request.POST.get("bio", "").strip()[
                : user._meta.get_field("bio").max_length
            ]
            # Avatar: only accept a known slug; ignore anything else (keep current).
            chosen_avatar = request.POST.get("avatar", "")
            if avatars.is_valid(chosen_avatar):
                user.avatar = chosen_avatar
            # Privacy: a checkbox; present in POST → private, absent → public.
            user.profile_private = bool(request.POST.get("profile_private"))
            fields = [
                "profile_header",
                "bio",
                "avatar",
                "profile_private",
            ]
            slug_ok = _apply_username(request, user, fields)
            user.save(update_fields=fields)
            about_ok = _save_about(request, user, silent=True)
            # Everything the page's single Save button submits is written here —
            # the sections have no save buttons of their own.
            taste_ok = _save_taste_answers(request, user, silent=True)
            _save_taste_prefs(request, user, silent=True)
            top_ok = _save_top_ten(request, user, silent=True)
            moments_ok = _save_moments(request, user, silent=True)
            companion_ok = _save_ai_companion_section(request, user)
            if (
                about_ok
                and taste_ok
                and top_ok
                and moments_ok
                and slug_ok
                and companion_ok
            ):
                messages.success(request, "Settings saved.")
        elif which == "goals":
            user.goals_enabled = request.POST.get("goals_enabled") == "on"
            user.save(update_fields=["goals_enabled"])
            messages.success(
                request,
                "Goals enabled." if user.goals_enabled else "Goals disabled.",
            )
        elif which == "tab_notes":
            # Instant toggle. ON clears every dismissal, so all the explainers
            # come back; OFF dismisses the lot at once. It therefore reads as
            # "are the explainers showing?" in both directions.
            if request.POST.get("tab_notes") == "on":
                user.dismissed_tab_notes = []
                note = "Section explainers are back."
            else:
                user.dismissed_tab_notes = list(TAB_NOTE_KEYS)
                note = "Section explainers hidden."
            user.save(update_fields=["dismissed_tab_notes"])
            messages.success(request, note)
        elif which == "member_cookie":
            # Instant toggle: checked = keep the cb_member cookie (default),
            # unchecked = opt out. When opted out, ReturningMemberMiddleware deletes
            # the cookie on this very response (the redirect below).
            user.member_cookie_disabled = request.POST.get("member_cookie") != "on"
            user.save(update_fields=["member_cookie_disabled"])
            messages.success(
                request,
                "Preference saved."
                if user.member_cookie_disabled
                else "We'll remember this device.",
            )
        elif which == "goal_emails":
            # Instant toggle: CineBrats' emails (the goals email, the score-moved
            # email). An email's own unsubscribe turns the same switch off.
            user.email_opt_out = request.POST.get("goal_emails") != "on"
            user.save(update_fields=["email_opt_out"])
            messages.success(
                request,
                "Emails off." if user.email_opt_out else "Emails on.",
            )
        elif which == "webhooks_enabled":
            # Master switch for outbound film-log webhooks (instant toggle). OFF by
            # default; nothing fires until it's on AND a URL is configured.
            user.webhooks_enabled = request.POST.get("webhooks_enabled") == "on"
            user.save(update_fields=["webhooks_enabled"])
            messages.success(
                request,
                "Webhooks enabled." if user.webhooks_enabled else "Webhooks disabled.",
            )
        return redirect("account_settings")

    connected = {sa.provider: sa for sa in SocialAccount.objects.filter(user=user)}
    social_rows = []
    for pid, label in SOCIAL_PROVIDERS:
        sa = connected.get(pid)
        detail = ""
        if sa:
            detail = (
                sa.extra_data.get("email") or sa.extra_data.get("name") or sa.uid or ""
            )
        social_rows.append(
            {
                "id": pid,
                "label": label,
                "connected": sa is not None,
                "detail": detail,
                "since": sa.date_joined if sa else None,
                "connect_url": f"/accounts/{pid}/login/?process=connect",
            }
        )

    from catalog.taste import COLLECTION_TYPES, FOREIGN_CHOICES, decade_labels
    from tracking.registry import groups_for

    decade_opts, _ = decade_labels()
    taste_rows = _taste_rows(user)
    # My Top Ten: the ten ranked slots, hydrated for the editor.
    top_ten_slots = []
    for i, tid in enumerate(_fav_slots(user), start=1):
        b = movie_basics(tid) if tid else None
        top_ten_slots.append(
            {
                "rank": i,
                "tmdb_id": tid or "",
                "label": f"{b['title']} ({b['year']})"
                if b and b.get("year")
                else (b["title"] if b else ""),
            }
        )

    timeline_rows, timeline_has_more = user_timeline(user, page=1)
    _enrich_timeline_films(timeline_rows, user)

    return render(
        request,
        "settings.html",
        {
            "profile_header_default": PROFILE_HEADER_DEFAULT,
            "profile_header_max": user._meta.get_field("profile_header").max_length,
            "username_min": PROFILE_SLUG_MIN,
            "username_max": PROFILE_SLUG_MAX,
            "bio_max": user._meta.get_field("bio").max_length,
            # The Taste menu: all 12, each with the member's current answer.
            "taste_rows": taste_rows,
            "taste_row_size": TASTE_ROW,
            "top_ten_slots": top_ten_slots,
            "top_ten_size": TOP_TEN,
            "moments": list(user.moments.all()),
            "moments_max": MAX_MOMENTS,
            "social_rows": social_rows,
            "single_login": sum(1 for r in social_rows if r["connected"]) <= 1,
            # About Me
            "countries": list(countries),  # [(code, name), ...]
            "current_country": user.country.code if user.country else "",
            "birth_year_min": MIN_BIRTH_YEAR,
            "birth_year_max": timezone.now().year - MIN_AGE,
            # Avatar picker: [(slug, label), ...] in display order + the current.
            "avatar_options": [
                {"slug": s, "label": lbl} for s, lbl, _svg in avatars.AVATARS
            ],
            "current_avatar": user.avatar,
            # "Things You're Tracking": one collapsible sub-box of activity per
            # type — computed only while the card is shown (SHOW_TRACKING_FEED).
            "tracking_groups": groups_for(user) if settings.SHOW_TRACKING_FEED else [],
            # Scoring Simulator: read-only "what-if" figures (never persisted).
            "simulator": simulator_data(user),
            # Taste answers (the /logger onboarding trio) — shown + editable here.
            "taste_foreign_choices": FOREIGN_CHOICES,
            "taste_decade_options": decade_opts,
            "taste_collection_types_all": COLLECTION_TYPES,
            "taste": {
                "foreign": user.taste_foreign,
                "oldest_decade": user.taste_oldest_decade,
                "collection_types": user.taste_collection_types or [],
            },
            # AI features rate limit: when they can next use one (None = now).
            "ai_next_available": user.ai_next_available_at(),
            # Outbound webhooks (Integrations card).
            "webhooks": list(user.webhooks.all()),
            # Letterboxd sync (Letterboxd card); None when not connected.
            "lb_connection": LetterboxdConnection.objects.filter(user=user).first(),
            "companion_tools": companion.TOOLS,
            "companion_custom": companion.CUSTOM,
            "companion_app_tools": companion.APP_TOOL_KEYS,
            "companion_open_web": companion.OPEN_WEB,
            "companion_open_app": companion.OPEN_APP,
            "companion_placeholder": companion.CUSTOM_PLACEHOLDER,
            "companion_url_max": companion.CUSTOM_URL_MAX,
            "companion_note_max": companion.NOTE_MAX,
            # Scoring Timeline — the ledger of how this score was built. Page 1
            # here; "Load more" pages through the profile_timeline endpoint.
            "timeline_rows": timeline_rows,
            "timeline_has_more": timeline_has_more,
            "timeline_slug": user.profile_slug,
        },
    )


# ---------------------------------------------------------------------------
# /home-preview — the proposed personal "Home" page, rendered from REAL data for
# the viewing user (or bigblackrobot when anonymous, for preview). A stand-alone,
# unlinked page while the design is in progress. Tracks / Canon Progress tabs are
# still placeholders. Reads only the id + hydrates live (favorites convention).
# ---------------------------------------------------------------------------
def _director_collage(person_id, limit=9):
    """Name + up to ``limit`` poster URLs of a TMDB person's directed films, for
    a director-type Taste card's collage. Cached (one day) keyed by person id."""
    key = f"home_dir_collage_{person_id}"
    hit = cache.get(key)
    if hit is not None:
        return hit
    from catalog import tmdb

    name, posters = "", []
    try:
        d = tmdb._get(f"/person/{person_id}", append_to_response="movie_credits")
    except Exception:
        d = None
    if d:
        name = d.get("name") or ""
        crew = (d.get("movie_credits") or {}).get("crew") or []
        directed = [
            c for c in crew if c.get("job") == "Director" and c.get("poster_path")
        ]
        seen = set()
        for c in sorted(directed, key=lambda x: x.get("popularity", 0), reverse=True):
            t = c.get("title")
            if t in seen:
                continue
            seen.add(t)
            posters.append("https://image.tmdb.org/t/p/w342" + c["poster_path"])
            if len(posters) >= limit:
                break
    result = {"name": name, "posters": posters}
    cache.set(key, result, 60 * 60 * 24)
    return result


# The Taste menu is answered in complete rows of six (see TASTE_ROW). A member
# answers either the first six or all twelve — never a partial second row, which
# would render as a ragged half-row on the Home page.
TASTE_ROW = 6
TASTE_MAX = 12


# A member pins up to this many Moments; unlike the Top Ten it is not
# all-or-nothing, so any count from 0 to MAX_MOMENTS is valid.
MAX_MOMENTS = 9

_YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def _youtube_id(raw):
    """The 11-character video id from whatever a member pasted — a full watch
    URL, a youtu.be short link, an embed URL, or the bare id. None if it isn't
    a recognisable id, so a typo is reported rather than stored."""
    raw = (raw or "").strip()
    if not raw:
        return None
    if _YT_ID.match(raw):
        return raw
    m = re.search(r"(?:v=|/embed/|/shorts/|youtu\.be/)([A-Za-z0-9_-]{11})", raw)
    return m.group(1) if m else None


def _section_submitted(request, sentinel):
    """Did this POST actually carry the named /settings section?

    Each of the Taste / Top Ten / Moments sections rewrites its rows wholesale
    on save, deriving "nothing" from "no fields". That makes an absent section
    indistinguishable from a deliberately emptied one — so a POST to the profile
    form that simply didn't include the section would silently delete a member's
    saved answers. Every section therefore submits a hidden sentinel; without it
    the save is a no-op, and clearing a section still works because its (blank)
    fields and the sentinel are both present.
    """
    return bool(request.POST.get(sentinel))


def _parse_top_ten(post):
    """Read ten ``fav_<rank>`` fields into ``(picked, error)``.

    All-or-nothing: ten films or none. A partial list is REFUSED — ``picked`` is
    None and ``error`` says why — because a half-filled Top Ten isn't a top ten.
    Duplicates are refused for the same reason the per-slot editor refuses
    them: the same film can't hold two ranks. Shared by the /settings form and
    the member page's Top Ten modal, so the two can never disagree about what
    a valid list is.
    """
    picked = []
    for rank in range(1, TOP_TEN + 1):
        raw = (post.get(f"fav_{rank}") or "").strip()
        if not raw:
            continue
        try:
            picked.append(int(raw))
        except ValueError:
            continue
    if picked and len(picked) < TOP_TEN:
        return None, (
            f"My Top Ten is all or nothing — pick {TOP_TEN} films or none. "
            f"You picked {len(picked)}. Nothing was changed."
        )
    if len(set(picked)) != len(picked):
        return None, "A film can only hold one Top Ten rank. Nothing was changed."
    return picked[:TOP_TEN], None


def _save_top_ten(request, user, silent=False):
    """Persist My Top Ten from the /settings form (see ``_parse_top_ten`` for
    the rules). Returns True when saved."""
    if not _section_submitted(request, "top_ten_submitted"):
        return True
    picked, error = _parse_top_ten(request.POST)
    if error:
        messages.error(request, error)
        return False
    _fav_save(user, picked)
    if not silent:
        messages.success(request, "My Top Ten updated.")
    return True


def _save_moments(request, user, silent=False):
    """Persist the member's Moments from three parallel field lists.

    Optional and variable-length: 0..MAX_MOMENTS. A row needs both a usable
    YouTube id and a title to count; a wholly blank row is ignored so an unused
    slot isn't an error. A bad video link is refused rather than dropped
    silently. Returns True when saved.
    """
    if not _section_submitted(request, "moments_submitted"):
        return True
    rows, error = _parse_moments(request.POST)
    if error:
        messages.error(request, error)
        return False
    _moments_write(user, rows)
    if not silent:
        messages.success(request, "Moments updated.")
    return True


def _parse_moments(post):
    """Read the two parallel Moment field lists into ``(rows, error)``.

    A row needs both a usable YouTube id and a title to count; a wholly blank
    row is ignored so an unused slot isn't an error. A bad video link is
    refused rather than dropped silently. Shared by the /settings form and
    the member page's Moments modal.
    """
    vids = post.getlist("moment_youtube")
    titles = post.getlist("moment_title")
    rows = []
    for raw_vid, title in zip(vids, titles):
        raw_vid, title = (raw_vid or "").strip(), (title or "").strip()
        if not raw_vid and not title:
            continue  # an untouched slot
        vid = _youtube_id(raw_vid)
        if not vid:
            return None, (
                f"“{title or raw_vid}” isn't a YouTube link we recognise. "
                "Nothing was changed."
            )
        if not title:
            return None, "Every Moment needs a title. Nothing was changed."
        rows.append((vid, title[:120]))
    if len(rows) > MAX_MOMENTS:
        return None, f"You can pin at most {MAX_MOMENTS} Moments. Nothing was changed."
    return rows, None


def _moments_write(user, rows):
    """Replace the member's Moments wholesale with ``rows`` of
    ``(youtube_id, title)``; position is the list order."""
    user.moments.all().delete()
    Moment.objects.bulk_create(
        [
            Moment(user=user, youtube_id=vid, title=title, position=i)
            for i, (vid, title) in enumerate(rows)
        ]
    )


@login_required
@require_GET
def moment_youtube_title(request):
    """``GET ?v=<link or id>`` → ``{"ok": true, "title": "…"}`` — the video's
    own title on YouTube, so a pasted link names its Moment without typing.
    Best-effort: an unknown link or an outage answers with an empty title and
    the member types one, exactly as before."""
    from accounts.youtube import video_title

    vid = _youtube_id(request.GET.get("v", ""))
    if not vid:
        return JsonResponse({"ok": True, "title": ""})
    return JsonResponse({"ok": True, "title": video_title(vid)})


def _save_taste_prefs(request, user, silent=False):
    """Persist the /logger onboarding trio (foreign · oldest decade · collection
    types). Each value is validated against its allowed set, so an unknown option
    simply clears the field rather than being stored."""
    from catalog.taste import COLLECTION_TYPES, FOREIGN_CHOICES, decade_labels

    foreign = request.POST.get("taste_foreign", "").strip()
    user.taste_foreign = foreign if foreign in FOREIGN_CHOICES else ""
    decade = request.POST.get("taste_oldest_decade", "").strip()
    labels, _ = decade_labels()
    user.taste_oldest_decade = decade if decade in labels else ""
    types = request.POST.getlist("taste_collection_types")
    user.taste_collection_types = [t for t in types if t in COLLECTION_TYPES]
    user.save(
        update_fields=[
            "taste_foreign",
            "taste_oldest_decade",
            "taste_collection_types",
        ]
    )
    if not silent:
        messages.success(request, "Taste preferences updated.")


def _taste_rows(user):
    """The full Taste menu (12), each with the member's current answer.

    Ordered by id so the two seeded sets stay grouped: the first six (the
    verdict questions) then the second six. Answers are hydrated from TMDB for
    display only — as everywhere else, just the id is stored.
    """
    answered = {
        a.question_id: a
        for a in TasteAnswer.objects.filter(user=user).select_related("question")
    }
    rows = []
    for q in TasteQuestion.objects.filter(is_active=True).order_by("id")[:TASTE_MAX]:
        a = answered.get(q.id)
        label, tmdb_id, poster_url = "", "", ""
        if a:
            if q.type == TasteQuestion.Type.DIRECTOR and a.answer_person_tmdb_id:
                tmdb_id = a.answer_person_tmdb_id
                collage = _director_collage(tmdb_id)
                label = collage["name"]
                poster_url = collage["posters"][0] if collage["posters"] else ""
            elif a.answer_tmdb_id:
                tmdb_id = a.answer_tmdb_id
                b = movie_basics(tmdb_id)
                label = b["title"] if b else ""
                poster_url = b.get("poster_url", "") if b else ""
        rows.append(
            {
                "id": q.id,
                "question": q.question,
                "type": q.type,
                "label": label,
                "tmdb_id": tmdb_id,
                "poster_url": poster_url,
                "answered": bool(tmdb_id),
            }
        )
    return rows


def _save_taste_answers(request, user, silent=False):
    """Persist the Taste menu from one ``tq_<question id>`` field per question.

    A blank field clears that answer. ``position`` is reassigned from the menu
    order on every save, so the Home page grid fills left to right with no gaps
    however the member filled the form in.

    The Taste grid is ``TASTE_ROW`` across, so only whole rows are accepted: 0,
    6 or 12 answers. A part-filled row is REFUSED outright — nothing is written
    and the caller is told, rather than silently storing something the profile
    would then decline to show. Returns True when the answers were saved.
    """
    if not _section_submitted(request, "taste_submitted"):
        return True
    rows = _taste_rows(user)
    keep, position = [], 0
    for row in rows:
        raw = (request.POST.get(f"tq_{row['id']}") or "").strip()
        if not raw:
            continue
        try:
            tmdb_id = int(raw)
        except ValueError:
            continue
        if tmdb_id <= 0:
            continue
        is_person = row["type"] == TasteQuestion.Type.DIRECTOR
        keep.append((row["id"], tmdb_id, is_person, position))
        position += 1
    if len(keep) % TASTE_ROW:
        messages.error(
            request,
            f"Taste answers come in rows of {TASTE_ROW} — answer "
            f"{TASTE_ROW} or {TASTE_MAX} of them, not {len(keep)}. "
            "Nothing was changed.",
        )
        return False
    # Wholesale replace: simpler than diffing, and position is derived anyway.
    TasteAnswer.objects.filter(user=user).delete()
    TasteAnswer.objects.bulk_create(
        [
            TasteAnswer(
                user=user,
                question_id=qid,
                position=pos,
                answer_person_tmdb_id=tmdb_id if is_person else None,
                answer_tmdb_id=None if is_person else tmdb_id,
            )
            for qid, tmdb_id, is_person, pos in keep
        ]
    )
    if not silent:
        messages.success(request, "Taste answers updated.")
    return True


def _home_taste(profile):
    """A user's chosen Taste answers, hydrated for the Home page's card grid:
    film answers → poster + director/year meta; director answers → poster collage.

    Trimmed to whole rows of ``TASTE_ROW``: the grid is six across, so a member
    with a part-filled second row would show a ragged half-row. Answering is
    all-or-nothing per row (see the /settings Taste card), so in practice this
    yields one row or two.
    """
    answers = (
        TasteAnswer.objects.filter(user=profile)
        .select_related("question")
        .order_by("position")
    )
    out = [c for c in (_taste_card(a) for a in answers) if c]
    return out[: (len(out) // TASTE_ROW) * TASTE_ROW]


def _taste_card(a):
    """One Taste answer hydrated for its card on the member page, or None when
    TMDB can't resolve it. ``qid`` / ``type`` / ``answer_id`` ride along so the
    owner's edit control can prefill the modal and name the row to change."""
    q = a.question
    base = {"qid": q.id, "type": q.type, "q": q.question}
    if q.type == TasteQuestion.Type.DIRECTOR and a.answer_person_tmdb_id:
        c = _director_collage(a.answer_person_tmdb_id)
        if not c["posters"] and not c["name"]:
            return None
        return {
            **base,
            "kind": "person",
            "title": c["name"],
            "meta": c["name"],
            "collage": c["posters"],
            "link": f"https://www.themoviedb.org/person/{a.answer_person_tmdb_id}",
            "answer_id": a.answer_person_tmdb_id,
        }
    if a.answer_tmdb_id:
        b = movie_basics(a.answer_tmdb_id)
        if not b:
            return None
        meta = " · ".join(x for x in [b.get("director"), str(b.get("year") or "")] if x)
        return {
            **base,
            "kind": "film",
            "title": b["title"],
            "meta": meta,
            "img": b.get("poster_url", ""),
            "link": b.get("tmdb_url", ""),
            "tmdb_id": a.answer_tmdb_id,
            "answer_id": a.answer_tmdb_id,
        }
    return None


def _taste_edit_context(request):
    """The context the three Taste-tab partials share when re-rendered for the
    owner after a modal save."""
    return {"is_owner": True, "settings_url": reverse("account_settings")}


def _save_ai_companion(user, data):
    """Store a member's AI Watch Companion choices from ``data`` (``tool``,
    ``custom_url``, ``note`` and ``open_in``). Returns an error sentence, or "" when saved.
    One rule for both callers — the /settings card (through
    ``_save_ai_companion_section``) and the Watch Guide's modal — so they
    cannot disagree about what is valid. A blank tool is allowed: it
    means "ask me again", and is how a member clears their choice. Choosing
    their own tool needs a usable address for it."""
    tool = (data.get("tool") or "").strip()
    if tool and tool != companion.CUSTOM and tool not in companion.TOOL_KEYS:
        return "That isn't one of the AI tools on offer."
    custom_url, error = companion.clean_custom_url(data.get("custom_url"))
    if error:
        return error
    if tool == companion.CUSTOM and not custom_url:
        return "Enter the web address of your own AI tool."
    user.ai_companion_tool = tool
    user.ai_companion_custom_url = custom_url
    user.ai_companion_note = companion.clean_note(data.get("note"))
    # A caller that does not send "open_in" (a page opened before the choice
    # existed) leaves the stored answer alone — but it is re-checked against
    # the tool either way, so it never outlives a tool that could honour it.
    wanted = data.get("open_in") if "open_in" in data else user.ai_companion_open_in
    user.ai_companion_open_in = companion.clean_open_in(wanted, tool)
    user.save(
        update_fields=[
            "ai_companion_tool",
            "ai_companion_custom_url",
            "ai_companion_note",
            "ai_companion_open_in",
        ]
    )
    return ""


def _save_ai_companion_section(request, user):
    """The AI Watch Companion card, as the /settings Save button submits it
    with the profile form. Its fields carry the section's own names there (the
    form is shared with the rest of the page); the rule is still
    ``_save_ai_companion``. A POST without the section's sentinel never touches
    it — a blank tool is a real answer here, so "absent" must not read as
    "cleared". Returns False, with the reason flashed, when it was refused."""
    if not _section_submitted(request, "ai_companion_submitted"):
        return True
    error = _save_ai_companion(
        user,
        {
            "tool": request.POST.get("ai_companion_tool", ""),
            "custom_url": request.POST.get("ai_companion_custom_url", ""),
            "note": request.POST.get("ai_companion_note", ""),
            "open_in": request.POST.get("ai_companion_open_in", ""),
        },
    )
    if error:
        messages.error(request, error)
        return False
    return True


@login_required
@require_POST
def ai_companion_save(request):
    """POST /settings/ai-companion/ — save the member's AI tool and standing
    note from the Watch Guide's modal, answering with what was stored (the note
    comes back tidied and bounded, and the page builds its prompt from that)."""
    error = _save_ai_companion(request.user, request.POST)
    if error:
        return JsonResponse({"ok": False, "error": error}, status=400)
    return JsonResponse(
        {
            "ok": True,
            "tool": request.user.ai_companion_tool,
            "custom_url": request.user.ai_companion_custom_url,
            "note": request.user.ai_companion_note,
            "open_in": request.user.ai_companion_open_in,
        }
    )


@login_required
@require_POST
def taste_answer_set(request):
    """POST /settings/taste/answer/ — change ONE Taste answer from the member
    page's per-question pencil.

    Only an answer already on the page can be changed here (the row keeps its
    position, so the grid never goes ragged); choosing which questions to
    answer stays on /settings, where the rows-of-six rule is explained. A film
    question takes a TMDB movie id, a director question a TMDB person id, and
    the id must resolve — a stale pick is refused rather than stored as a card
    that would then render blank. Answers with the freshly rendered card."""
    try:
        qid = int(request.POST.get("question") or "")
        tmdb_id = int(request.POST.get("tmdb_id") or "")
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "bad_input"}, status=400)
    if tmdb_id <= 0:
        return JsonResponse({"ok": False, "error": "bad_input"}, status=400)
    answer = (
        TasteAnswer.objects.filter(user=request.user, question_id=qid)
        .select_related("question")
        .first()
    )
    if answer is None:
        return JsonResponse({"ok": False, "error": "not_answered"}, status=404)
    if answer.question.type == TasteQuestion.Type.DIRECTOR:
        c = _director_collage(tmdb_id)
        if not c["name"] and not c["posters"]:
            return JsonResponse({"ok": False, "error": "unresolved"}, status=404)
        answer.answer_person_tmdb_id, answer.answer_tmdb_id = tmdb_id, None
    else:
        if not movie_basics(tmdb_id):
            return JsonResponse({"ok": False, "error": "unresolved"}, status=404)
        answer.answer_tmdb_id, answer.answer_person_tmdb_id = tmdb_id, None
    answer.save(update_fields=["answer_tmdb_id", "answer_person_tmdb_id"])
    card = _taste_card(answer)
    html = render_to_string(
        "partials/_taste_card.html",
        {"t": card, **_taste_edit_context(request)},
        request=request,
    )
    return JsonResponse({"ok": True, "html": html})


@login_required
@require_POST
def top_ten_save(request):
    """POST /settings/top-ten/ — the member page's Top Ten modal. Takes the
    same ten ``fav_<rank>`` fields as the /settings form and applies the same
    all-or-nothing rule through ``_parse_top_ten``; answers with the rendered
    list so the page can swap it in place."""
    picked, error = _parse_top_ten(request.POST)
    if error:
        return JsonResponse({"ok": False, "error": error}, status=400)
    _fav_save(request.user, picked)
    html = render_to_string(
        "partials/_home_top_ten.html",
        {"top_ten": _home_top_ten(request.user), **_taste_edit_context(request)},
        request=request,
    )
    return JsonResponse({"ok": True, "html": html})


@login_required
@require_POST
def moments_save(request):
    """POST /settings/moments/ — the member page's Moments modal. Takes the
    same two parallel field lists as the /settings form (``_parse_moments``)
    and answers with the rendered Moments box body."""
    rows, error = _parse_moments(request.POST)
    if error:
        return JsonResponse({"ok": False, "error": error}, status=400)
    _moments_write(request.user, rows)
    html = render_to_string(
        "partials/_home_moments.html",
        {"moments": _home_moments(request.user), **_taste_edit_context(request)},
        request=request,
    )
    return JsonResponse({"ok": True, "html": html})


def _home_moments(profile):
    """A user's pinned Moments (youtube id + title), in order."""
    return [{"vid": m.youtube_id, "title": m.title} for m in profile.moments.all()]


def _home_top_ten(profile):
    """The user's My Top Ten, hydrated to {pos, title, director_last, year} rows.
    Empty slots are skipped (the Home list just shows the filled picks)."""
    rows, pos = [], 0
    for tid in profile.fav_films or []:
        if not tid:
            continue
        b = movie_basics(tid)
        if not b:
            continue
        pos += 1
        rows.append(
            {
                "pos": pos,
                "title": b["title"],
                "director_last": b.get("director_last", ""),
                "year": b.get("year", ""),
                "tmdb": b.get("tmdb_url", ""),
                "tmdb_id": tid,
            }
        )
    return rows


def _canon_maps():
    """(film_value, cent_map, film_collections) — the canon lookups the shared
    film-modal payload needs. Computed once per request and passed to builders."""
    film_value = catalog_index()["value"]
    cent_map = dict(
        Film.objects.filter(orphaned_via_campaign=False)
        .annotate(k=Count("memberships"))
        .values_list("id", "k")
    )
    # {name, slug} per collection, matching catalog's builder — the shared modal
    # needs the slug to render each collection as a link.
    film_collections = {}
    for cf in CollectionFilm.objects.select_related("collection").order_by(
        "collection__name"
    ):
        film_collections.setdefault(cf.film_id, []).append(
            {"name": cf.collection.name, "slug": cf.collection.slug}
        )
    return film_value, cent_map, film_collections


def _film_modal_payload(f, rating, maps):
    """Full data-* payload for the shared film modal, for one Film + its rating.
    ``rating`` may be ``None`` (a Letterboxd import with no source rating) — it's
    treated exactly like an unseen film's blank rating everywhere this payload
    is consumed (an empty ``data-rating`` is the site's existing convention;
    the film modal's slider already falls back to 0.5 when it can't parse one).
    ``value`` is the film's canon Cinephilia value (0.0 if not in the canon) —
    the Activity diary shows a points chip only when it's > 0."""
    film_value, cent_map, film_collections = maps
    value = film_value.get(f.id, 0.0)
    rating_str = f"{rating:.2f}" if rating is not None else ""
    return {
        "film_id": f.id,
        "title": f.title,
        "poster": f.poster_url,
        "rating": rating_str,
        # rating without the leading zero (".73"), and a band for color-coding the
        # big rating in the log table: high (>=.75) accent, low (<.25) faint, else ink
        "rating_short": rating_str[1:] if rating_str.startswith("0.") else rating_str,
        "rating_band": (
            "unrated"
            if rating is None
            else "high"
            if float(rating) >= 0.75
            else "low"
            if float(rating) < 0.25
            else "mid"
        ),
        "desc": f.overview,
        "value": value,
        "points": fmt_points(value),
        "alt": f.alternate_title or "",
        "director": f.director or "",
        "country": f.country or "",
        "year": f.release_date.year if f.release_date else "",
        "centrality": cent_map.get(f.id, 1),
        "tmdb_url": f.tmdb_url,
        "reviews_url": f.reviews_url,
        "trailer_url": f.trailer_search_url,
        "analysis_url": f.analysis_search_url,
        "watch_url": f.watch_url,
        "collections_json": json.dumps(
            film_collections.get(f.id, []), ensure_ascii=False
        ),
    }


def _watched_band_ids(profile):
    """(bucket_ids, unrated_ids) — every film this member has logged, bucketed
    into the resonance bands, each bucket in DISPLAY order.

    The single source of truth for "which band is this film in", shared by the
    page and its "Show all" expander. Both used to decide it independently —
    this Python pass and a SQL range — and they disagreed on the top band; see
    ``_home_watched_group_rows``. Cheap: film id + rating only, no Film join.
    """
    rows = list(
        UserFilm.objects.filter(user=profile)
        .exclude(film__orphaned_via_campaign=True)
        .order_by(F("rating").desc(nulls_last=True), "film__title")
        .values_list("film_id", "rating")
    )
    bucket_ids = [[] for _ in _RATING_BANDS]
    unrated_ids = []
    for fid, rating in rows:
        bi = band_index(rating)
        if bi is None:
            unrated_ids.append(fid)
        else:
            bucket_ids[bi].append(fid)
    return bucket_ids, unrated_ids


def _home_watched_groups(profile, maps, shown=50):
    """Every film the user has logged, bucketed into resonance bands (high→low),
    each capped at ``shown`` — the rest is loaded lazily by
    ``activity_watched_group`` when a member actually clicks "Show all" on
    that band (see ``_home_log``'s docstring for the same reasoning: a member
    can have thousands of logged films, so building a full film-modal payload
    for every single one on every page load doesn't scale). A film with no
    rating (a Letterboxd import that had none) falls into its own trailing
    "Not Yet Rated" group rather than a resonance band — there's nothing to
    band it by yet.

    Each group's ``key`` is what ``activity_watched_group`` expects back: the
    band's index into ``_RATING_BANDS`` as a string, or ``"unrated"``.
    """
    bucket_ids, unrated_ids = _watched_band_ids(profile)

    # One targeted query (with the Film join) for exactly the rows that need a
    # full payload: the first `shown` of each band.
    need_ids = {fid for ids in bucket_ids for fid in ids[:shown]}
    need_ids.update(unrated_ids[:shown])
    ufs_by_film_id = {
        uf.film_id: uf
        for uf in UserFilm.objects.filter(
            user=profile, film_id__in=need_ids
        ).select_related("film")
    }

    def _payloads(ids):
        return [
            _film_modal_payload(
                ufs_by_film_id[fid].film, ufs_by_film_id[fid].rating, maps
            )
            for fid in ids
        ]

    groups = []
    for bi, ids in enumerate(bucket_ids):
        if not ids:
            continue
        _lo, _hi, phrase, rng, bg, text, bed, pattern = _RATING_BANDS[bi]
        groups.append(
            {
                "key": str(bi),
                "phrase": phrase,
                "range": rng,
                "bg": bg,
                "text": text,
                "bed": bed,
                "pattern": pattern,
                "total": len(ids),
                "films": _payloads(ids[:shown]),
                "more": max(0, len(ids) - shown),
            }
        )
    if unrated_ids:
        # Reuses the mutedest band's palette — this isn't a resonance level,
        # just "no verdict yet".
        _lo, _hi, _phrase, _rng, bg, text, bed, pattern = _RATING_BANDS[-1]
        groups.append(
            {
                "key": "unrated",
                "phrase": "Not Yet Rated",
                "range": "imported without a rating",
                "bg": bg,
                "text": text,
                "bed": bed,
                "pattern": pattern,
                "total": len(unrated_ids),
                "films": _payloads(unrated_ids[:shown]),
                "more": max(0, len(unrated_ids) - shown),
            }
        )
    return groups


def _home_watched_group_rows(profile, maps, key, offset):
    """Full payload rows for one "Films Watched" band, beyond the first
    ``offset`` already rendered on the page — fetched only once a member
    clicks "Show all" on that band (see ``_home_watched_groups``).

    It buckets through ``_watched_band_ids``, the SAME pass the page uses,
    rather than re-expressing the bands as a SQL range. Two implementations of
    "which band is this film in" had already drifted: the top band's upper
    bound is the sentinel 1.001, and Django quantizes a lookup value to the
    field's 2 decimal places, so ``rating__lt=1.001`` became ``rating < 1.00``
    and dropped every film rated exactly 1.00. Those sort first, so they filled
    the 50 the page shows — and the expander then sliced [offset:] out of a set
    that excluded them, returning films that were never meant to be next and,
    for a member with under 50 films rated 0.75-0.99, returning nothing at all.

    Returns ``None`` for a key that doesn't parse (a 400, not everything or
    nothing)."""
    bucket_ids, unrated_ids = _watched_band_ids(profile)
    if key == "unrated":
        ids = unrated_ids
    else:
        try:
            band_index = int(key)
        except ValueError:
            return None
        if not 0 <= band_index < len(bucket_ids):
            return None
        ids = bucket_ids[band_index]
    wanted = ids[offset:]
    if not wanted:
        return []
    ufs = {
        uf.film_id: uf
        for uf in UserFilm.objects.filter(
            user=profile, film_id__in=wanted
        ).select_related("film")
    }
    # Rebuilt in the bucket's order — a film__in query returns whatever order
    # the plan likes, and this list has to continue where the page left off.
    return [
        _film_modal_payload(ufs[fid].film, ufs[fid].rating, maps)
        for fid in wanted
        if fid in ufs
    ]


_LOG_HEAD = 9  # rows shown as "Recently Watched" blocks, ahead of the grouped table

# How the Activity diary orders every row it shows. The watch date is the diary's
# chronology, but most films share a date with several others — everything logged
# in one sitting lands on today — and a sort on watch_date ALONE leaves their
# order up to the query plan, so a film just logged could surface anywhere inside
# its own day instead of at the top. log_date is the tiebreaker that fixes it:
# insert-only, "when they told us", so the newest log leads its day. The pk
# settles the rest (a Letterboxd import writes a whole day in one transaction, so
# those share a log_date too), which also makes the order stable across the first
# paint and the on-demand group fetch — they must agree or paging a group would
# repeat or drop rows.
_DIARY_ORDER = ("-watch_date", "-log_date", "-id")


def _log_group_key_label(watch_date, this_year):
    """(key, label) for one watch date's group in the Activity log table.

    Every year is ONE group, the current year included ("2026" / "2026"). The
    current year used to split into months ("2026-02" / "Mar 2026"), which put
    a run of month rows above the years in the period index; the index reads
    better as one list of years, so the month split is gone. The key is what
    `activity_log_group` (the on-demand endpoint) parses back into a filter —
    it still accepts a month key, so an old deep link keeps working; the label
    is what the header shows."""
    return str(watch_date.year), str(watch_date.year)


def _log_index(groups):
    """The Activity diary's period index, folded for the sidebar.

    ``_home_log`` hands back one flat group per current-year month and one
    per past year. Flat, a twenty-year log is a sidebar of twenty-five rows.
    Here the years of the CURRENT decade stand alone (the current year among
    them), and every older year nests under its DECADE ("2010s", with the
    decade's total), the most recent of those open and the rest folded.
    Entries are ``{"kind": "year", "group"}`` or ``{"kind": "decade", "label",
    "count", "years": [groups], "open"}`` (a ``"month"`` entry is still
    emitted for a month key, should one ever be handed in).
    """
    index, decades = [], {}
    this_decade = (timezone.now().year // 10) * 10
    for g in groups:
        if _GROUP_KEY_MONTH_RE.match(g["key"]):
            index.append({"kind": "month", "group": g})
            continue
        decade = (int(g["key"]) // 10) * 10
        if decade == this_decade:
            index.append({"kind": "year", "group": g})
            continue
        if decade not in decades:
            decades[decade] = {
                "kind": "decade",
                "label": f"{decade}s",
                "key": f"d{decade}",
                "count": 0,
                "years": [],
                # Every decade starts folded; the client unfolds the one that
                # holds the selected period, so a selection is never hidden.
                "open": False,
            }
            index.append(decades[decade])
        decades[decade]["count"] += g["count"]
        decades[decade]["years"].append(g)
    return index


def _log_row(uf, maps, now):
    """One Activity-log row: the shared film-modal payload plus the fields the
    log table/blocks need (logged date, relative "days ago"). Past 90 days,
    "days ago" stops being a useful sense of recency, so the Recently Watched
    blocks (the only consumer of ``days_ago``) show the actual date instead."""
    row = _film_modal_payload(uf.film, uf.rating, maps)
    # The diary is a record of WATCHING, so every date it shows is the watch
    # date. log_date stays on the row for the modal, which lets a member edit
    # the watch date and needs to show what it is now.
    row["watch_date"] = uf.watch_date.isoformat() if uf.watch_date else ""
    row["logged_dt"] = uf.watch_date
    days = (now.date() - uf.watch_date).days if uf.watch_date else 0
    if days > 90:
        row["days_ago"] = uf.watch_date.strftime("%b %-d, %Y")
    elif days <= 0:
        row["days_ago"] = "Today"
    elif days == 1:
        row["days_ago"] = "1 day ago"
    else:
        row["days_ago"] = f"{days} days ago"
    return row


def _home_log(profile, maps):
    """The Activity log's *first paint* only — see ``activity_log_group`` for
    what a member expands into view later.

    A member can have thousands of logged films, and the old version built a
    full film-modal payload (poster/collections/etc, several hundred bytes of
    HTML per row) for every single one on every page load, whether or not its
    section was ever opened. Only two things need full payloads up front: the
    "Recently Watched" blocks (a fixed first ``_LOG_HEAD`` rows) and whichever
    group is shown expanded by default (the most recent one, right below
    them) — everything else starts collapsed, so it only needs its header
    (label + count), fetched cheaply, with real rows loaded on demand by
    ``activity_log_group`` when a member actually opens that section.

    Returns (head_rows, groups, undated_count):
    - head_rows: full payloads for the first ``_LOG_HEAD`` rows that carry a
      watch date, newest-watched first.
    - groups: one dict per group among the *remaining* dated rows, in
      reverse-chron order, each ``{"key", "label", "count", "rows"}`` — only
      the first group (the one rendered expanded) has non-empty ``rows``
      (full payloads); every other group's ``rows`` is ``[]``.
    - undated_count: how many logged films have no watch date at all ("seen,
      but I don't remember when") — rendered alphabetically, lazily, via group
      key "bd" (see ``activity_log_group``).
    """
    now = timezone.now()
    this_year = now.year

    # Cheap pass: just enough per row (id, watch date) to split dated from
    # undated, preserve order, and compute exact group boundaries/counts — no
    # Film join, no payload building, for the whole (possibly huge) log.
    # Ordered by watch_date: the diary is a chronology of WATCHING.
    all_rows = list(
        UserFilm.objects.filter(user=profile)
        .exclude(film__orphaned_via_campaign=True)
        .order_by(*_DIARY_ORDER)
        .values_list("id", "watch_date")
    )
    undated_count = sum(1 for _id, d in all_rows if d is None)
    dated_ids_in_order = [rid for rid, d in all_rows if d is not None]
    dated_dt_by_id = {rid: d for rid, d in all_rows if d is not None}

    head_ids = dated_ids_in_order[:_LOG_HEAD]
    rest_ids = dated_ids_in_order[_LOG_HEAD:]

    groups = []
    for rid in rest_ids:
        key, label = _log_group_key_label(dated_dt_by_id[rid], this_year)
        if groups and groups[-1]["key"] == key:
            groups[-1]["count"] += 1
            groups[-1]["_ids"].append(rid)
        else:
            groups.append(
                {"key": key, "label": label, "count": 1, "_ids": [rid], "rows": []}
            )

    # Full payloads only for the head rows and the first (expanded-by-default)
    # group — one targeted query with the Film join, instead of one per row.
    need_payload_ids = list(head_ids) + (groups[0]["_ids"] if groups else [])
    ufs_by_id = {
        uf.id: uf
        for uf in UserFilm.objects.filter(id__in=need_payload_ids).select_related(
            "film"
        )
    }

    head_rows = [_log_row(ufs_by_id[rid], maps, now) for rid in head_ids]
    if groups:
        groups[0]["rows"] = [
            _log_row(ufs_by_id[rid], maps, now) for rid in groups[0]["_ids"]
        ]
    for g in groups:
        del g["_ids"]

    return head_rows, groups, undated_count


_GROUP_KEY_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_GROUP_KEY_YEAR_RE = re.compile(r"^\d{4}$")


def _home_log_group_rows(profile, maps, key):
    """Full payload rows for one Activity-log group, identified by the same
    key ``_home_log`` hands to the template — "YYYY-MM" (a current-year
    month), "YYYY" (a past year, every month collapsed together), or "bd"
    (the films with no watch date, sorted alphabetically since there is no
    chronology to sort them by). Returns ``None`` for a key that doesn't parse
    — the view turns that into a 400 rather than silently returning everything
    or nothing."""
    now = timezone.now()
    if key == "bd":
        qs = (
            UserFilm.objects.filter(user=profile, watch_date__isnull=True)
            .exclude(film__orphaned_via_campaign=True)
            .select_related("film")
        )
        # _log_row so every group's rows share one shape (incl. logged_dt) —
        # the view serializes that field unconditionally; the frontend just
        # doesn't render it for this group (no real watch date to show).
        rows = [_log_row(uf, maps, now) for uf in qs]
        rows.sort(key=lambda r: r["title"].lower())
        return rows

    if _GROUP_KEY_MONTH_RE.match(key):
        year, month = (int(p) for p in key.split("-"))
        qs = UserFilm.objects.filter(
            user=profile,
            watch_date__year=year,
            watch_date__month=month,
        )
    elif _GROUP_KEY_YEAR_RE.match(key):
        qs = UserFilm.objects.filter(user=profile, watch_date__year=int(key))
    else:
        return None

    qs = (
        qs.exclude(film__orphaned_via_campaign=True)
        .select_related("film")
        .order_by(*_DIARY_ORDER)
    )
    return [_log_row(uf, maps, now) for uf in qs]


def _home_decades(profile):
    """All Films → 'By Decade' bar viz: a COUNT of every film the user has seen
    (canon and non-canon alike), bucketed by release decade from the 1910s to the
    current decade. Unlike the profile's canon heatmap this has no denominator —
    it's a raw tally, so the bars are scaled to the busiest decade."""
    end = (timezone.now().year // 10) * 10
    decades = list(range(1910, end + 10, 10))
    counts = dict.fromkeys(decades, 0)
    for year in (
        UserFilm.objects.filter(user=profile)
        .exclude(film__orphaned_via_campaign=True)
        .exclude(film__release_date__isnull=True)
        .values_list("film__release_date__year", flat=True)
    ):
        d = max(1910, (year // 10) * 10)  # clamp the rare pre-1910 film into the 1910s
        if d in counts:
            counts[d] += 1
    peak = max(counts.values()) or 1
    rows = []
    for d in decades:
        pct = round(100 * counts[d] / peak)
        rows.append(
            {
                "label": f"{d}s",
                "count": counts[d],
                "pct": pct,
                # The count is drawn at the bottom of the bar; it only sits fully on
                # the dark fill once the bar covers roughly the bottom third of the
                # track. Below that it must be dark ink on the light track instead.
                "on_fill": pct >= 30,
            }
        )
    return rows


def _track_icon_library():
    """Every pickable track icon, for the icon-picker grid."""
    from tracks import icons as track_icons

    return [
        {"name": n, "svg": mark_safe(track_icons.body(n))}  # noqa: S308 — bundled paths
        for n in track_icons.NAMES
    ]


def _home_tracks(profile, maps=None):
    """The member's Tracks for the /home-preview Tracks tab. Each is rendered as
    its own full-width section with a film table, and every film is rendered —
    the track itself collapses, so there is nothing for a per-track expander to
    do that the collapse doesn't already do."""
    from tracks import icons as track_icons
    from tracks.models import Track

    maps = maps or _canon_maps()
    # One query for the viewer's own ratings, so each row's modal opens with the
    # rating already set rather than looking unseen.
    seen_ratings = dict(
        UserFilm.objects.filter(user=profile).values_list("film_id", "rating")
    )
    rows = []
    for t in (
        Track.objects.filter(user=profile)
        .prefetch_related("entries__film")
        # The member's own order (Track.Meta.ordering: position, then newest
        # first for the ones they have never moved). Spelling an order out here
        # instead is what made dragging a track look like it had not saved.
        .order_by(*Track._meta.ordering)
    ):
        films = [
            # The full modal payload, so a poster/title in a track opens the
            # same film modal as a tile anywhere else on the site.
            {
                **_film_modal_payload(e.film, seen_ratings.get(e.film_id), maps),
                "note": e.note,
                "checked": e.checked,
            }
            for e in t.entries.select_related("film").order_by("position", "id")
        ]
        rows.append(
            {
                "slug": t.slug,
                "title": t.title,
                "description": t.description,
                "is_ranked": t.is_ranked,
                "is_public": t.is_public,
                "hide_description": t.hide_description,
                "hide_notes": t.hide_notes,
                "max_films": t.max_films,
                "icon": t.icon,
                "icon_svg": mark_safe(track_icons.body(t.icon)),  # noqa: S308 — our own bundled Lucide paths
                "count": len(films),
                "checked_count": sum(1 for f in films if f["checked"]),
                "films": films,
            }
        )
    return rows


def _home_goals(profile, seen_ids):
    """The My Goals box's context, built through catalog's shared helper so the
    Canon Progress tab renders the very same component as /canon."""
    from catalog.models import CollectionFilm
    from catalog.views import goals_context
    from scoring.scoring import get_canon_index

    idx = get_canon_index()
    ratings = {
        fid: f"{r:.2f}"
        for fid, r in UserFilm.objects.filter(user=profile).values_list(
            "film_id", "rating"
        )
        if r is not None
    }
    maps = _canon_maps()

    def film_payload(f, _membership):
        row = _film_modal_payload(f, Decimal(ratings.get(f.id, "0")), maps)
        row["seen"] = f.id in seen_ids
        row["rating"] = ratings.get(f.id, "")
        row["poster_url"] = row["poster"]
        return row

    goal_col_ids = set(
        Goal.objects.filter(user=profile).values_list("collection_id", flat=True)
    )
    goal_film_ids = (
        set(
            CollectionFilm.objects.filter(collection_id__in=goal_col_ids).values_list(
                "film_id", flat=True
            )
        )
        if goal_col_ids
        else set()
    )
    # rich_recs: this page has no /canon film grid, so the box's client-side
    # re-render (after a goal is added or removed) can't read seen state and
    # film payloads off the .coll__tile elements — ship them in the data island.
    ctx = goals_context(
        profile,
        seen_ids,
        idx,
        film_payload,
        goal_col_ids,
        goal_film_ids,
        rich_recs=True,
    )
    # State the "recommend me a goal" modal needs.
    from ops.models import Setting

    try:
        per_day = int(Setting.get("ai_uses_per_day", "1") or 1)
    except (TypeError, ValueError):
        per_day = 1
    ctx["ai_next_available"] = profile.ai_next_available_at()
    ctx["ai_uses_per_day"] = max(1, per_day)
    ctx["films_rated_count"] = len(ratings)
    from accounts.goal_suggestions import watch_next

    ctx["watch_next"] = watch_next(profile, idx) if goal_col_ids else None
    return ctx


def _home_canon(seen_ids):
    """Canon Progress: every collection, grouped by the Lens it belongs to.

    Each row carries a TICK LIST — one mark per film, filled for the ones seen.
    A mark always stands for exactly ONE film and names it on hover, and every
    mark on the page is the same size, so a collection with more films than the
    track can hold at that size ships a SAMPLE of ``TICKS_MAX`` rather than a
    smaller mark. The sample is drawn against the collection's own id, so it is
    the same set on every load; the true counts print beside the strip, so the
    row still says how big the collection really is.

    Marks run CHRONOLOGICALLY by release date, so the strip has the shape of
    the collection itself and a gap shows you which era you have missed.

    Takes no ``profile``, unlike its sibling ``_home_*`` builders: the only
    viewer-dependent thing left on a row is which marks are filled, and that
    comes from ``seen_ids``.
    """
    from random import Random

    from catalog.sorting import collection_sort_key
    from scoring.scoring import get_canon_index

    # As many full-size marks as the widest Progress track holds. The page
    # caps at 1120px, which leaves the strip 478px once the cell's padding and
    # the gap before the dissolve come off — 43 marks at the strip's 11px
    # pitch. Past that the marks would have to shrink, and a mark that is a
    # different size in one table than another claims a difference that isn't
    # there. Narrower windows show fewer of the same 43 (the CSS cuts to a
    # whole mark); they are a sample either way. Re-measure this if a column
    # is added to or taken off that table — dropping the View column moved it
    # from 37.
    TICKS_MAX = 43
    idx = get_canon_index()
    metas = {c.id: c for c in Collection.objects.select_related("lens")}
    # A tick needs the film's name (it is the mark's label) and its release
    # date (the marks run in chronological order) — nothing else.
    films_meta = {
        fid: (title, released)
        for fid, title, released in Film.objects.values_list(
            "id", "title", "release_date"
        )
    }

    # ``size_sum`` adds the collections' sizes and only scales the segment
    # bar. It is NOT a film count: a film in three collections is in it three
    # times, and printing it as one ("203 of 1,516") contradicted the header's
    # own "135 of 1,120". Every count of FILMS is a set, here and per Lens.
    rows, size_sum = [], 0
    canon_films, lens_films = set(), defaultdict(set)
    for cid, size in idx["coll_size"].items():
        c = metas.get(cid)
        if not size or c is None:
            continue
        seen = len(idx["coll_films"][cid] & seen_ids)
        pct = round(100 * seen / size)
        size_sum += size
        # ``canon_film_ids`` is the header's own definition of the canon (it
        # leaves out a film a campaign orphaned), so the two cannot disagree.
        in_canon = idx["coll_films"][cid] & idx["canon_film_ids"]
        canon_films |= in_canon
        lens_films[c.lens.slug] |= in_canon
        # Oldest first. This used to bunch the seen films at the front, which
        # made the filled run read left to right but threw away the chronology
        # — and meant the strip told you how MUCH you had seen without ever
        # showing you WHERE the gaps were.
        # Over the ceiling, the marks that show are a random sample of the
        # collection rather than its first N — the head of a chronological
        # list is the oldest films, so truncating it would quietly turn every
        # long row into a strip about the 1930s. Seeded on the collection, so
        # the sample holds still between loads.
        members = idx["coll_films"][cid]
        if len(members) > TICKS_MAX:
            pool = sorted(members)
            Random(cid).shuffle(pool)
            members = set(pool[:TICKS_MAX])
        ordered = sorted(
            members,
            key=lambda f: (
                films_meta.get(f, ("", None))[1] or date.max,
                films_meta.get(f, ("", None))[0].lower(),
            ),
        )
        # Every mark stands for exactly one film and names it. A collection
        # with more films than there are marks simply stops at the last one
        # that fits — a scaled strip whose marks stood for ~N films each could
        # not name anything, which made hovering a long row useless.
        #
        # `on` is per-FILM, never positional: it was `i < seen`, which only
        # held while every seen film sat at the front. Ordered by date they are
        # interleaved, and a positional flag would light the wrong marks.
        ticks = [
            {
                "on": fid in seen_ids,
                "tip": films_meta.get(fid, ("", None))[0],
                "film_id": fid,
            }
            for fid in ordered
        ]
        lens_slug = c.lens.slug if c.lens else ""
        # The track a short strip leaves over is filled in CSS now, by a
        # halftone dissolve on the page's own dot grid. It used to carry a run
        # of the collection's posters, which read as a second, louder index of
        # the same collection and pulled the eye off the strip that is the
        # point of the column.
        rows.append(
            {
                "name": c.name,
                "slug": c.slug,
                "lens": lens_slug,
                # What the table's Collection column alphabetises by: an
                # Auteur files under the director's family name, everything
                # else under its name minus a leading article.
                "sort_name": collection_sort_key(c.name, lens_slug),
                "size": size,
                "seen": seen,
                "pct": pct,
                "ticks": ticks,
            }
        )

    done = [r for r in rows if r["pct"] >= 100]
    started = sorted(
        [r for r in rows if 0 < r["pct"] < 100],
        key=lambda r: (-r["pct"], r["name"].lower()),
    )
    untouched = sorted(
        [r for r in rows if r["seen"] == 0], key=lambda r: r["name"].lower()
    )

    # The hero rule: one segment per collection, width proportional to its share
    # of the canon, sorted most-consumed first so the whole thing reads as a
    # single descending run of ink.
    segments = [
        {
            "name": r["name"],
            # Each segment IS its collection, so it drills in like any other
            # handle on one — the shared [data-cdx] handler takes the slug.
            "slug": r["slug"],
            "pct": r["pct"],
            "seen": r["seen"],
            "size": r["size"],
            "width": (100 * r["size"] / size_sum) if size_sum else 0,
        }
        for r in sorted(rows, key=lambda r: (-r["pct"], -r["size"]))
    ]

    # The canon is browsed by LENS, not by how far through a collection you
    # are: three boxes, one per Lens, each opening the same table. Within a
    # Lens the most-finished collections lead, so the rows read as a run of
    # descending progress and the untouched ones collect at the foot.
    lenses = []
    for slug, label in (
        ("movements", "Movements"),
        ("auteurs", "Auteurs"),
        ("lists", "Lists"),
    ):
        run = sorted(
            (r for r in rows if r["lens"] == slug),
            key=lambda r: (-r["pct"], r["sort_name"]),
        )
        lens_total = len(lens_films[slug])
        lens_seen = len(lens_films[slug] & seen_ids)
        lenses.append(
            {
                "slug": slug,
                "label": label,
                "rows": run,
                "count": len(run),
                "n_done": sum(1 for r in run if r["pct"] >= 100),
                "films_seen": lens_seen,
                "films_total": lens_total,
                "pct": round(100 * lens_seen / lens_total) if lens_total else 0,
                "empty": f"No {label} collections in the canon yet.",
            }
        )

    films_total = len(canon_films)
    films_seen = len(canon_films & seen_ids)
    return {
        "lenses": lenses,
        "segments": segments,
        "n_done": len(done),
        "n_started": len(started),
        "n_untouched": len(untouched),
        "n_total": len(rows),
        "films_seen": films_seen,
        "films_total": films_total,
        "pct": round(100 * films_seen / films_total) if films_total else 0,
    }


def _home_badges(profile, seen_ids):
    """The Badges tab, as ``(summary, badges)``.

    ``summary`` is the single shareable plate that sums up the member's whole
    record (generated on demand — it's per-member, not per-collection).
    ``badges`` is a FLAT list of every completed Collection's badge, ordered by
    Lens then name so related plates still sit together, but without the tab
    being broken into per-Lens sections."""
    from catalog import badge as badge_art
    from scoring.scoring import get_canon_index

    # The badge names its holder by their username — the only name we keep.
    member_name = profile.profile_slug
    # The badge is a share artefact, so it prints where to find this member.
    profile_url = f"cinebrats.com/{profile.profile_slug}"
    idx = get_canon_index()
    lens_order = {"movements": 0, "auteurs": 1, "lists": 2}
    completed = [
        cid
        for cid, size in idx["coll_size"].items()
        if size and idx["coll_films"][cid] <= seen_ids
    ]
    rows = []
    for c in (
        Collection.objects.filter(id__in=completed)
        .select_related("lens")
        .order_by("name")
    ):
        lens_slug = c.lens.slug if c.lens else ""
        rows.append(
            {
                "name": c.name,
                "slug": c.slug,
                "lens": lens_slug,
                "size": idx["coll_size"].get(c.id, 0),
                "svg": badge_art.render(c, member_name, profile_url),
                "_ord": lens_order.get(lens_slug, 9),
            }
        )
    rows.sort(key=lambda r: (r["_ord"], r["name"].lower()))

    lens_labels = {"movements": "Movements", "auteurs": "Auteurs", "lists": "Lists"}
    groups = [
        (
            s,
            lens_labels[s],
            sorted((r["name"] for r in rows if r["lens"] == s), key=str.lower),
        )
        for s in ("movements", "auteurs", "lists")
    ]
    # No collections finished yet → no master plate. A summary badge certifying
    # "expert in 0 collections" is worse than showing none at all.
    if not rows:
        return None, rows
    score, _pct = user_score(profile)
    stats = catalog_stats()
    summary = {
        "name": member_name,
        "count": len(rows),
        "slug": f"cinebrats-{profile.profile_slug}-record",
        "svg": badge_art.generate_summary_badge(
            member_name,
            profile.profile_slug,
            groups,
            len(seen_ids),
            films_total=f"{stats['film_count']:,}",
            score=fmt_points(score),
            score_max=fmt_points(stats["max_score"]),
            profile_url=profile_url,
        ),
    }
    return summary, rows


def film_modal_payload_for(user, film):
    """One film's modal payload as seen by ``user`` — the film's own metadata
    plus the three per-viewer fields (seen, rating, watch date), which are
    simply empty for an anonymous viewer.

    Split out of ``film_modal_data`` so a non-GET caller can build the same
    payload without going through that view (which is ``require_GET``) — the
    Logger's Single Film mode POSTs a TMDB id and needs this back in the same
    response. Keep the two in step by having exactly one builder.
    """
    rating, watch_date, logged = None, None, False
    if getattr(user, "is_authenticated", False):
        row = (
            UserFilm.objects.filter(user=user, film=film)
            .values("rating", "watch_date")
            .first()
        )
        if row:
            logged, rating, watch_date = True, row["rating"], row["watch_date"]
    payload = _film_modal_payload(
        film, rating if rating is not None else 0, _canon_maps()
    )
    payload["seen"] = logged
    if rating is None:
        payload["rating"] = ""
    # The day they watched it: "" means logged with no date recorded ("I don't
    # remember"). The modal fetches this when its log panel opens rather than
    # every tile carrying it — only a logged film has one, and only then.
    payload["watch_date"] = watch_date.isoformat() if watch_date else ""
    return payload


@require_GET
def film_modal_data(request, film_id):
    """One film's modal payload.

    The Canon Progress tick strips carry only a film id — inlining the full
    payload on ~1,450 marks would add close to a megabyte to the page — so a
    tick fetches its data the first time it's clicked and then opens the shared
    modal like any other trigger.

    Public, because a member page is public: a logged-out visitor clicking a
    film must be able to open it. The film metadata here is the same data the
    public /canon tiles already carry; the only per-viewer fields are seen and
    rating, which are simply empty for an anonymous viewer.
    """
    film = get_object_or_404(Film, pk=film_id)
    return JsonResponse(
        {"ok": True, "film": film_modal_payload_for(request.user, film)}
    )


@require_GET
def film_modal_data_by_tmdb(request, tmdb_id):
    """The same modal payload, addressed by TMDB id.

    Taste answers and My Top Ten store only a TMDB id and may point at films
    that were never ingested into the canon, so they cannot use the pk route.
    A film we DO hold resolves to the full payload (points, collections, the
    viewer's own rating); anything else is built from cached TMDB basics so the
    modal still opens — just without canon figures.
    """
    film = Film.objects.filter(tmdb_id=tmdb_id).first()
    if film is not None:
        return film_modal_data(request, film.pk)
    basics = movie_basics(tmdb_id)
    if not basics:
        raise Http404()
    # An UNSAVED Film carries the action-URL logic (reviews, trailer, analysis,
    # watch), so those formulas live in exactly one place. Nothing is written —
    # opening a modal must not ingest a film.
    year = basics.get("year") or ""
    stub = Film(
        tmdb_id=tmdb_id,
        title=basics.get("title", ""),
        director=basics.get("director", ""),
        release_date=date(int(year), 1, 1) if str(year).isdigit() else None,
    )
    poster = basics.get("poster_url", "")
    payload = {
        "film_id": "",
        "title": stub.title,
        "alt": stub.title,
        "director": stub.director,
        "country": "",
        "year": year,
        "desc": basics.get("overview", ""),
        "points": "",
        "poster": poster,
        "poster_url": poster,
        "tmdb_url": stub.tmdb_url,
        "reviews_url": stub.reviews_url if stub.release_date else "",
        "trailer_url": stub.trailer_search_url if stub.release_date else "",
        "analysis_url": stub.analysis_search_url if stub.release_date else "",
        "watch_url": stub.watch_url,
        "collections_json": "[]",
        "centrality": "",
        "rating": "",
        "seen": False,
    }
    return JsonResponse({"ok": True, "film": payload})


@ensure_csrf_cookie
def member_page(request, slug):
    """A member's page at /<profile_slug>/ — the site's home for a signed-in
    member and the public face of any member.

    One template serves both: the OWNER gets the editing affordances (tracks,
    goals, badge sharing, settings links), a visitor gets the same page rendered
    from that member's data with those removed. A visitor can still open a film
    and log it — that writes to the VISITOR's own account, not the page owner's.

    ``ensure_csrf_cookie`` so the shared film modal's log/rate POST works here.
    """
    User = get_user_model()
    profile = get_object_or_404(User, profile_slug=slug)
    # A private page is visible only to its owner; everyone else 404s (the same
    # rule the old profile page enforced).
    if profile.profile_private and request.user.pk != profile.pk:
        raise Http404()
    is_owner = request.user.is_authenticated and request.user.pk == profile.pk

    score, score_pct = user_score(profile)
    stats = catalog_stats()
    seen_ids = set(
        UserFilm.objects.filter(user=profile)
        .exclude(film__orphaned_via_campaign=True)
        .values_list("film_id", flat=True)
    )
    completed = 0
    for col in Collection.objects.all():
        member_ids = set(col.memberships.values_list("film_id", flat=True))
        if member_ids and member_ids <= seen_ids:
            completed += 1

    about_socials = []
    if profile.twitter_url:
        about_socials.append(("twitter", profile.twitter_url))
    if profile.letterboxd_url:
        about_socials.append(("letterboxd", profile.letterboxd_url))
    if profile.imdb_url:
        about_socials.append(("imdb", profile.imdb_url))
    if profile.website_url:
        about_socials.append(("website", profile.website_url))
    about_location = ", ".join(
        b
        for b in [
            profile.region.strip(),
            (profile.country.name if profile.country else ""),
        ]
        if b
    )
    maps = _canon_maps()
    log_head, log_groups, log_undated_count = _home_log(profile, maps)
    badge_summary, badge_list = _home_badges(profile, seen_ids)
    # Whole-number score + max for the compact top-metric (decimals dropped so the
    # "N of M" pair fits without overflow); commas kept. Elsewhere use fmt_points.
    score_int = f"{round(score):,}"
    max_score_int = f"{round(stats['max_score']):,}"
    canon_seen_count = len(seen_ids & get_canon_index()["canon_film_ids"])
    # Films WATCHED this year — not logged this year. A film with no watch date
    # is no evidence of a viewing in any particular year, so it doesn't count.
    films_this_year = (
        UserFilm.objects.filter(user=profile, watch_date__year=timezone.now().year)
        .exclude(film__orphaned_via_campaign=True)
        .count()
    )

    return render(
        request,
        "home_page.html",
        {
            "profile_user": profile,
            "display_name": profile.profile_slug,
            "profile_header": profile.profile_header or PROFILE_HEADER_DEFAULT,
            "handle": profile.profile_slug,
            "card_version": _card_version(profile),
            "is_owner": is_owner,
            "score": fmt_points(score),
            "max_score": fmt_points(stats["max_score"]),
            "score_int": score_int,
            "max_score_int": max_score_int,
            "pct": score_pct,
            "films_count": len(seen_ids),
            "canon_film_count": stats["film_count"],
            "canon_films_pct": (
                round(100 * len(seen_ids) / stats["film_count"])
                if stats["film_count"]
                else None
            ),
            "collections_completed": completed,
            "collection_count": stats["collection_count"],
            "canon_seen_count": canon_seen_count,
            "films_this_year": films_this_year,
            "rating_avg": (
                f"{_rating_avg:.2f}"
                if (
                    _rating_avg := (
                        UserFilm.objects.filter(user=profile)
                        .exclude(film__orphaned_via_campaign=True)
                        .aggregate(a=Avg("rating"))["a"]
                    )
                )
                is not None
                else None
            ),
            "about_age": profile.age_decade,
            "about_location": about_location,
            "about_socials": about_socials,
            "about_bio": profile.bio,
            "home_nav": [
                "Activity",
                "Film Log",
                "Taste",
                "Tracks",
                "Canon",
                "Badges",
            ],
            "tracks": _home_tracks(profile, maps),
            "canon": _home_canon(seen_ids),
            "guide_box": guide_box(seen_ids),
            **_home_goals(profile, seen_ids),
            "track_icons": _track_icon_library(),
            "badge_summary": badge_summary,
            "badges": badge_list,
            "taste": _home_taste(profile),
            "moments": _home_moments(profile),
            "decades": _home_decades(profile),
            "watched_groups": _home_watched_groups(profile, maps),
            "log_head": log_head,
            "log_groups": log_groups,
            "log_index": _log_index(log_groups),
            "log_undated_count": log_undated_count,
            "top_ten": _home_top_ten(profile),
            # The owner's Taste-tab modals size themselves from these.
            "top_ten_size": TOP_TEN,
            "moments_max": MAX_MOMENTS,
        },
    )


@require_GET
def activity_log_group(request, slug):
    """GET /<slug>/activity-log-group/?group=<key> — a collapsed Activity-log
    section's rows, fetched only once a member actually opens it (see
    ``_home_log`` for why: full payloads for every row, for every section, on
    every page load doesn't scale to a member with thousands of logs). Same
    visibility rule as the profile page itself: a private profile 404s for
    anyone but its owner, rather than leaking log rows through this endpoint."""
    User = get_user_model()
    profile = get_object_or_404(User, profile_slug=slug)
    if profile.profile_private and request.user.pk != profile.pk:
        raise Http404()

    key = request.GET.get("group", "")
    maps = _canon_maps()
    rows = _home_log_group_rows(profile, maps, key)
    if rows is None:
        return JsonResponse(
            {"ok": False, "error": "Unrecognized group key."}, status=400
        )

    for row in rows:
        # The "bd" group has no watch date at all — serialize it as empty rather
        # than crashing on None, and the client simply renders no date for it.
        row["logged_dt"] = row["logged_dt"].isoformat() if row["logged_dt"] else ""
    return JsonResponse({"ok": True, "rows": rows})


@require_GET
def activity_watched_group(request, slug):
    """GET /<slug>/activity-watched-group/?group=<key>&offset=<n> — the rest of
    one "Films Watched" resonance band's tiles, beyond what's already on the
    page, fetched only once a member clicks "Show all" on that band (see
    ``_home_watched_groups`` for why). Same visibility rule as the profile
    page itself: a private profile 404s for anyone but its owner."""
    User = get_user_model()
    profile = get_object_or_404(User, profile_slug=slug)
    if profile.profile_private and request.user.pk != profile.pk:
        raise Http404()

    key = request.GET.get("group", "")
    try:
        offset = int(request.GET.get("offset", "0"))
    except ValueError:
        offset = -1
    if offset < 0:
        return JsonResponse({"ok": False, "error": "Bad offset."}, status=400)

    maps = _canon_maps()
    rows = _home_watched_group_rows(profile, maps, key, offset)
    if rows is None:
        return JsonResponse(
            {"ok": False, "error": "Unrecognized group key."}, status=400
        )
    return JsonResponse({"ok": True, "rows": rows})


# ---------------------------------------------------------------------------
# /viz/* — DESIGN MOCKUPS ONLY (fake, seeded data). Three data-visualization
# studies of a member's canon activity, each inspired by a classic infographic
# idiom. Delete these views + templates/viz_*.html + the /viz/ routes when done.
# ---------------------------------------------------------------------------
def _viz_rng():
    import random

    return random.Random(1975)  # fixed seed → identical mock every load


_VIZ_LENS_COLORS = {
    "Movements": "#3f7d7b",  # teal
    "Auteurs": "#2f4b6e",  # navy
    "Lists": "#c79a3e",  # gold
}

_VIZ_COLLECTIONS = [
    ("French New Wave", "Movements", 22),
    ("Mumblecore", "Movements", 14),
    ("New Hollywood", "Movements", 20),
    ("Italian Neorealism", "Movements", 12),
    ("German Expressionism", "Movements", 11),
    ("The Films of Kubrick", "Auteurs", 13),
    ("The Films of Varda", "Auteurs", 15),
    ("The Films of Kurosawa", "Auteurs", 18),
    ("The Films of Wong Kar-wai", "Auteurs", 10),
    ("Greatest Films of All Time", "Lists", 50),
    ("21st Century, So Far", "Lists", 40),
    ("Essential Film Noir", "Lists", 24),
    ("Criterion Essentials", "Lists", 30),
    ("Cannes Palme d'Or", "Lists", 26),
]


def viz_dubois(request):
    """Stacked-proportion bars, one per collection (Loved / Seen / Unseen),
    in the W.E.B. Du Bois data-portrait idiom."""
    r = _viz_rng()
    rows = []
    for name, lens, total in _VIZ_COLLECTIONS:
        seen = r.randint(int(total * 0.2), total)
        loved = int(seen * r.uniform(0.15, 0.5))
        seen_only = seen - loved
        unseen = total - seen

        def pct(x, t=total):
            return round(100 * x / t, 2)

        rows.append(
            {
                "name": name,
                "lens": lens,
                "total": total,
                "seen": seen,
                "loved_pct": pct(loved),
                "seen_pct": pct(seen_only),
                "unseen_pct": pct(unseen),
            }
        )
    return render(request, "viz_dubois.html", {"rows": rows})


def viz_dots(request):
    """Dot-matrix field: every dot is a canon film, arranged by decade (column).
    Shade = how thoroughly seen; the member's most-explored decade glows red."""
    r = _viz_rng()
    decades = [
        "1930s",
        "1940s",
        "1950s",
        "1960s",
        "1970s",
        "1980s",
        "1990s",
        "2000s",
        "2010s",
        "2020s",
    ]
    highlight = 7  # 2000s — the member's signature decade
    cols, rowsn, cell, rad, pad = len(decades), 26, 20, 5.5, 8

    def _dot(c, row):
        return {
            "cx": round(pad + rad + c * cell, 1),
            "cy": round(pad + rad + row * cell, 1),
            "r": rad,
            "hot": c == highlight,
            "op": round(
                r.uniform(0.4, 1.0) if c == highlight else r.uniform(0.1, 0.85), 2
            ),
        }

    dots = [_dot(c, row) for c in range(cols) for row in range(rowsn)]
    w = pad * 2 + (cols - 1) * cell + 2 * rad
    h = pad * 2 + (rowsn - 1) * cell + 2 * rad
    col_x = [round(pad + rad + c * cell, 1) for c in range(cols)]
    return render(
        request,
        "viz_dots.html",
        {
            "dots": dots,
            "w": round(w, 1),
            "h": round(h, 1),
            "decades": list(zip(decades, col_x)),
            "hot_decade": decades[highlight],
        },
    )


def viz_timeline(request):
    """A century of cinema as an annotated barcode: one bar per year, its
    segments the canon films of that year (colored by Lens, faded if unseen),
    with margin notes bracketing the movements — after Eliot's Waste Land map."""
    r = _viz_rng()
    notes = {
        1927: "Sound arrives — The Jazz Singer",
        1941: "Citizen Kane rewrites the grammar",
        1948: "Italian Neorealism at its peak",
        1959: "The French New Wave breaks",
        1967: "New Hollywood begins",
        1975: "The blockbuster is born — Jaws",
        1994: "The indie boom — Pulp Fiction",
        2007: "A banner year for American film",
        2019: "Parasite crosses over",
    }
    rows = []
    for y in range(1927, 2025):
        n = r.choices([0, 1, 2, 3, 4], weights=[2, 4, 5, 3, 1])[0]
        segs = [
            {
                "color": _VIZ_LENS_COLORS[r.choice(list(_VIZ_LENS_COLORS))],
                "seen": r.random() < 0.5,
            }
            for _ in range(n)
        ]
        rows.append({"year": y, "segs": segs, "note": notes.get(y)})
    half = (len(rows) + 1) // 2
    return render(
        request,
        "viz_timeline.html",
        {
            "col_a": rows[:half],
            "col_b": rows[half:],
            "lenses": _VIZ_LENS_COLORS.items(),
        },
    )
