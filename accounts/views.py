import json
import re
from collections import Counter, defaultdict
from itertools import groupby

from allauth.socialaccount.models import SocialAccount
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db.models import Avg, Count, Max
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from django.views.generic import TemplateView
from django_countries import countries

from accounts import avatars
from accounts.card import render_card, render_instagram_card
from accounts.models import (
    IMDB_NAME_ID_RE,
    LETTERBOXD_USERNAME_RE,
    MIN_BIRTH_YEAR,
    TWITTER_HANDLE_RE,
    Goal,
    ProfileAnswer,
    ProfileQuestion,
    TasteAnswer,
    TasteQuestion,
    UserFilm,
)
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


@login_required
@require_POST
def beta_notice_dismiss(request):
    """Dismiss the persistent "early beta" notice for good (stored on the user, so
    it stays dismissed on every device)."""
    request.user.beta_notice_dismissed = True
    request.user.save(update_fields=["beta_notice_dismissed"])
    return JsonResponse({"ok": True})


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


class MemberHomeView(LoginRequiredMixin, TemplateView):
    """The signed-in home at /home. Anonymous visitors are bounced to the
    marketing landing (/) to sign in."""

    template_name = "member_home.html"
    login_url = "/"


# "All films watched" grouped into resonance bands (high → low). Each band has
# a name, a range label (higher number first), and a brand-aligned color set
# (tile bg / text / mosaic bed). Bounds: lower inclusive, upper exclusive (top
# band includes 1.0). Quartered — easy to retune here.
_RATING_BANDS = [
    # (lo, hi, phrase, range, tile_bg, text, bed, pattern) — Deep is white; the
    # other three share one off-white, differentiated by a subtle tile pattern.
    (
        0.75,
        1.001,
        "Deep Resonance",
        "1.00 – 0.75",
        "#eee4c7",
        "#1a1712",
        "#d8ca9e",
        "cross",
    ),
    (
        0.50,
        0.75,
        "Strong Resonance",
        "0.75 – 0.50",
        "#f2f0ea",
        "#1a1712",
        "#d3d0ca",
        "grid",
    ),
    (
        0.25,
        0.50,
        "Faint Resonance",
        "0.50 – 0.25",
        "#f2f0ea",
        "#1a1712",
        "#d3d0ca",
        "hatch",
    ),
    (
        0.00,
        0.25,
        "Little Resonance",
        "0.25 – 0.00",
        "#f2f0ea",
        "#1a1712",
        "#d3d0ca",
        "dots",
    ),
]


def _enrich_timeline_films(rows):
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
    for r in rows:
        for it in r["items"]:
            f = films.get(it.get("film_id"))
            if f:
                it["film"] = _modal_payload(f, idx, coll_map)
    return rows


@method_decorator(ensure_csrf_cookie, name="dispatch")
class ProfileView(TemplateView):
    """A cinephile's public profile at /<profile_slug>. Viewable by anyone —
    it's a shareable page. 404s on an unknown slug. ``ensure_csrf_cookie`` so
    the shared film modal's log/rate POST works when opened from here."""

    template_name = "profile.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        User = get_user_model()
        profile = get_object_or_404(User, profile_slug=self.kwargs["slug"])
        # A private profile is visible only to its owner; everyone else 404s.
        if profile.profile_private and self.request.user.pk != profile.pk:
            raise Http404()
        score, score_pct = user_score(profile)  # score_pct: % of catalog max
        stats = catalog_stats()
        max_score = stats["max_score"]
        # Campaign-orphaned films are out of the canon — excluded from every
        # count/surface on the profile (heatmap, watched grid, completion checks).
        seen_ids = set(
            UserFilm.objects.filter(user=profile)
            .exclude(film__orphaned_via_campaign=True)
            .values_list("film_id", flat=True)
        )
        # Decade-coverage heatmap: across film history (earliest canon decade →
        # today), the share of each decade's canon films this user has seen. Two
        # cheap reads, computed on demand like the rest of the profile. Lives in
        # #live-rest, so it re-renders after a log/unlog for free.
        film_years = dict(
            Film.objects.filter(orphaned_via_campaign=False).values_list(
                "id", "release_date__year"
            )
        )
        total_by_decade = Counter((y // 10) * 10 for y in film_years.values())
        seen_by_decade = Counter(
            (film_years[fid] // 10) * 10 for fid in seen_ids if fid in film_years
        )
        decade_coverage = []
        if total_by_decade:
            end = (timezone.now().year // 10) * 10
            for dec in range(min(total_by_decade), end + 1, 10):
                total = total_by_decade.get(dec, 0)
                seen = seen_by_decade.get(dec, 0)
                decade_coverage.append(
                    {
                        "label": f"{dec}s",
                        "yy": f"{dec % 100:02d}",  # two-digit tick under each cell
                        "total": total,
                        "seen": seen,
                        # None = this decade has no canon films (a gap, styled empty)
                        "pct": round(100 * seen / total) if total else None,
                    }
                )
        # Each film's centrality = its count of real (non-honorable) memberships.
        cent_map = dict(
            Film.objects.filter(orphaned_via_campaign=False)
            .annotate(k=Count("memberships"))
            .values_list("id", "k")
        )
        # Per-film Cinephilia value (for the "points" shown in the film modal).
        film_value = catalog_index()["value"]
        completed = 0
        completed_collections = []
        for col in Collection.objects.select_related("lens").order_by("name"):
            members = list(col.memberships.select_related("film"))
            member_ids = {m.film_id for m in members}
            if not member_ids or not (member_ids <= seen_ids):
                continue
            completed += 1
            # Points from seeing the whole Collection = Σ √centrality over members.
            points = sum(cent_map.get(fid, 1) ** 0.5 for fid in member_ids)
            n = len(members)
            # Max 5 posters; if the Collection has fewer than 5 films, show 4.
            limit = 5 if n >= 5 else 4
            posters = [m.film.poster_url for m in members if m.film.poster_url][:limit]
            completed_at = UserFilm.objects.filter(
                user=profile, film_id__in=member_ids
            ).aggregate(d=Max("created_at"))["d"]
            lens_name = col.lens.name
            years = [m.film.release_date.year for m in members if m.film.release_date]
            if years and min(years) != max(years):
                span = f"{min(years)}–{max(years)}"
            elif years:
                span = str(years[0])
            else:
                span = "—"
            completed_collections.append(
                {
                    "name": col.name,
                    "slug": col.slug,
                    "lens": lens_name[:-1] if lens_name.endswith("s") else lens_name,
                    "lens_slug": col.lens.slug,
                    "lens_group": lens_name,
                    "date": completed_at,
                    "film_count": n,
                    "years": span,
                    "points": fmt_points(points),
                    "posters": posters,
                }
            )

        # Group completed collections by Lens for display, in the canonical lens
        # order (Lists → Movements → Auteurs), each group alphabetical within.
        _lens_order = {"lists": 0, "movements": 1, "auteurs": 2}
        completed_collections.sort(
            key=lambda c: (_lens_order.get(c["lens_slug"], 9), c["name"].lower())
        )
        completed_by_lens = []
        for _slug, items in groupby(
            completed_collections, key=lambda c: c["lens_slug"]
        ):
            items = list(items)
            completed_by_lens.append(
                {"lens": items[0]["lens_group"], "collections": items}
            )

        # One column per goal SLOT (1..3 = MAX_GOALS), mirroring /canon's My Goals:
        # a filled tile where the user holds a goal, an empty "pick one" placeholder
        # where they don't. Suppressed entirely if the user has turned Goals off.
        goal_columns = []
        if profile.goals_enabled:
            goals_by_slot = {
                g.slot: g
                for g in Goal.objects.filter(user=profile).select_related("collection")
            }
            for slot in range(1, 4):  # 3 goal slots (catalog.views.MAX_GOALS)
                g = goals_by_slot.get(slot)
                if not g:
                    goal_columns.append({"num": slot, "empty": True})
                    continue
                col = g.collection
                member_ids = set(col.memberships.values_list("film_id", flat=True))
                pct = (
                    round(100 * len(member_ids & seen_ids) / len(member_ids))
                    if member_ids
                    else 0
                )
                goal_columns.append(
                    {
                        "num": slot,
                        "empty": False,
                        "name": col.name,
                        "slug": col.slug,
                        "icon_svg": col.icon_svg,
                        "pct": pct,
                        "film_count": len(member_ids),
                    }
                )

        # Every watched film, bucketed into resonance bands (high → low). Only
        # non-empty bands are shown.
        # film_id -> collection names it belongs to (for the modal's "Collections:")
        film_collections = {}
        for cf in CollectionFilm.objects.select_related("collection"):
            film_collections.setdefault(cf.film_id, []).append(cf.collection.name)

        buckets = [[] for _ in _RATING_BANDS]
        for uf in (
            UserFilm.objects.filter(user=profile)
            .exclude(film__orphaned_via_campaign=True)
            .select_related("film")
            .order_by("-rating", "film__title")
        ):
            r = float(uf.rating)
            for bi, band in enumerate(_RATING_BANDS):
                if band[0] <= r < band[1]:
                    f = uf.film
                    buckets[bi].append(
                        {
                            "film_id": f.id,
                            "title": f.title,
                            "poster": f.poster_url,
                            "rating": f"{uf.rating:.2f}",
                            # Not a collection context → the modal shows the overview.
                            "desc": f.overview,
                            "points": fmt_points(film_value.get(f.id, 0.0)),
                            # full payload so the shared film modal can populate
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
                    )
                    break
        watched_groups = []
        for bi, films in enumerate(buckets):
            if not films:
                continue
            _lo, _hi, phrase, rng, bg, text, bed, pattern = _RATING_BANDS[bi]
            watched_groups.append(
                {
                    "phrase": phrase,
                    "range": rng,
                    "bg": bg,
                    "text": text,
                    "bed": bed,
                    "pattern": pattern,
                    "films": films,
                }
            )

        # --- About Me card (real data; empty pieces are hidden in the template)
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
        about_questions = []
        for a in (
            ProfileAnswer.objects.filter(user=profile)
            .select_related("question")
            .order_by("id")[:2]
        ):
            url = ""
            if a.question.type == ProfileQuestion.Type.FILM and a.answer_tmdb_id:
                b = movie_basics(a.answer_tmdb_id)
                value = b["title"] if b else ""
                url = b["tmdb_url"] if b else ""  # links the film to its TMDB page
            else:
                value = a.answer_text
            if value:
                about_questions.append(
                    {"label": a.question.question, "value": value, "url": url}
                )

        timeline_rows, timeline_has_more = user_timeline(profile, page=1)
        _enrich_timeline_films(timeline_rows)

        ctx.update(
            {
                "profile_user": profile,
                "display_name": profile.get_full_name() or profile.profile_slug,
                "about_age": profile.age_decade,
                "about_location": about_location,
                "about_socials": about_socials,
                "about_questions": about_questions,
                "timeline_rows": timeline_rows,
                "timeline_has_more": timeline_has_more,
                "handle": profile.profile_slug,
                "profile_header": profile.profile_header or PROFILE_HEADER_DEFAULT,
                "score": fmt_points(score),
                "max_score": fmt_points(max_score),
                "pct": score_pct,  # score as % of the catalog maximum
                "films_count": len(seen_ids),
                "canon_film_count": stats["film_count"],  # total films in the canon
                "canon_films_pct": (  # films seen as % of the whole canon
                    round(100 * len(seen_ids) / stats["film_count"])
                    if stats["film_count"]
                    else None
                ),
                "collections_completed": completed,
                "collection_count": stats["collection_count"],  # total collections
                "decade_coverage": decade_coverage,
                "goal_columns": goal_columns,
                "completed_collections": completed_collections,
                "completed_by_lens": completed_by_lens,
                # for the shared film modal's "my avg rating" marker
                "rating_count": len(seen_ids),
                "rating_avg": (
                    f"{UserFilm.objects.filter(user=profile).exclude(film__orphaned_via_campaign=True).aggregate(a=Avg('rating'))['a']:.2f}"
                    if seen_ids
                    else None
                ),
                # Every film the user has seen, as a rating-tinted mosaic tile.
                "watched_groups": watched_groups,
                # My Top Ten: a fixed TOP_TEN rows, each a hydrated film or an empty
                # slot. The owner can click any row to fill/replace it (see below).
                "fav_slots": self._fav_slots_display(profile),
                # only the profile's owner may edit their Top Ten
                "is_owner": (
                    self.request.user.is_authenticated
                    and self.request.user.pk == profile.pk
                ),
            }
        )
        return ctx

    @staticmethod
    def _fav_slots_display(profile):
        """TOP_TEN positional rows for the profile: each is a hydrated film dict
        (with ``pos``/``filled``) or an empty ``{pos, filled: False}``."""
        raw = profile.fav_films or []
        rows = []
        for i in range(TOP_TEN):
            tid = raw[i] if i < len(raw) else None
            basics = movie_basics(tid) if tid else None
            if basics:
                rows.append({"pos": i + 1, "filled": True, **basics})
            else:
                rows.append({"pos": i + 1, "filled": False})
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
                "name": u.first_name or u.get_full_name() or u.profile_slug,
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
                "name": u.first_name or u.get_full_name() or u.profile_slug,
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
def profile_timeline(request, slug):
    """JSON page of a profile's score timeline (the "Load more" endpoint)."""
    from django.template.defaultfilters import date as date_filter

    User = get_user_model()
    profile = get_object_or_404(User, profile_slug=slug)
    if profile.profile_private and request.user.pk != profile.pk:
        raise Http404()
    try:
        page = int(request.GET.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    rows, has_more = user_timeline(profile, page=page)
    _enrich_timeline_films(rows)
    for r in rows:
        r["when"] = date_filter(r["when"], "M j, Y")
    return JsonResponse({"rows": rows, "has_more": has_more, "page": page})


def _card_data(profile):
    """The figures the shareable score card shows — mirrors the profile page so
    the card and the page never disagree."""
    score, score_pct = user_score(profile)
    seen_ids = set(
        UserFilm.objects.filter(user=profile)
        .exclude(film__orphaned_via_campaign=True)
        .values_list("film_id", flat=True)
    )
    # decade coverage (same computation as ProfileView, condensed to pct only)
    film_years = dict(
        Film.objects.filter(orphaned_via_campaign=False).values_list(
            "id", "release_date__year"
        )
    )
    total_by_decade = Counter((y // 10) * 10 for y in film_years.values() if y)
    seen_by_decade = Counter(
        (film_years[fid] // 10) * 10 for fid in seen_ids if film_years.get(fid)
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
        "name": profile.get_full_name() or profile.first_name or profile.profile_slug,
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
    ver = (
        UserScore.objects.filter(user=profile)
        .values_list("updated_at", flat=True)
        .first()
    )
    key = f"pcard:{profile.pk}:{ver.timestamp() if ver else 0}"
    png = cache.get(key)
    if png is None:
        png = render_card(_card_data(profile))
        cache.set(key, png, 60 * 60 * 24 * 7)  # a week (key changes when score does)
    resp = HttpResponse(png, content_type="image/png")
    resp["Cache-Control"] = "public, max-age=86400"
    return resp


def _instagram_card_data(profile):
    """Figures for the Instagram share card — mirrors the profile's film/score
    counts so the card never disagrees with the page."""
    score, _pct = user_score(profile)
    seen = (
        UserFilm.objects.filter(user=profile)
        .exclude(film__orphaned_via_campaign=True)
        .values_list("film_id", flat=True)
        .distinct()
        .count()
    )
    return {
        "films": seen,
        "canon_total": catalog_stats()["film_count"],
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
    ver = (
        UserScore.objects.filter(user=profile)
        .values_list("updated_at", flat=True)
        .first()
    )
    key = f"igcard:{profile.pk}:{ver.timestamp() if ver else 0}"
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


def _save_questions(request, user, silent=False):
    """Replace the user's chosen profile questions (≤2) from two slot inputs.
    Skips empty/incomplete slots and silently drops a duplicate question.
    ``silent`` suppresses the success flash (for the unified page save)."""
    slots, chosen = [], set()
    for i in (1, 2):
        qid = (request.POST.get(f"q{i}_question") or "").strip()
        if not qid:
            continue
        try:
            q = ProfileQuestion.objects.get(pk=int(qid))
        except (ValueError, ProfileQuestion.DoesNotExist):
            continue
        if q.id in chosen:
            continue
        if q.type == ProfileQuestion.Type.FILM:
            try:
                tmdb = int(request.POST.get(f"q{i}_tmdb_id") or "")
            except ValueError:
                continue
            if not movie_basics(tmdb):
                continue
            slots.append((q, "", tmdb))
        else:
            text = (request.POST.get(f"q{i}_text") or "").strip()[:120]
            if not text:
                continue
            slots.append((q, text, None))
        chosen.add(q.id)
    # Wholesale replace so slot order == row insertion order (see ProfileAnswer).
    ProfileAnswer.objects.filter(user=user).delete()
    for q, text, tmdb in slots:
        ProfileAnswer.objects.create(
            user=user, question=q, answer_text=text, answer_tmdb_id=tmdb
        )
    if not silent:
        messages.success(request, "Profile questions updated.")


@login_required(login_url="/")
def tracking_group_feed(request, key):
    """The "Load more" endpoint for one tracking sub-box: the next page (10) of
    that group's activity, rendered, to append client-side."""
    from django.template.loader import render_to_string

    from tracking.registry import group_page

    rows, has_more = group_page(request.user, key, request.GET.get("page", 1))
    html = render_to_string(
        "partials/_tracker_events.html", {"tracker_events": rows}, request=request
    )
    return JsonResponse({"html": html, "has_more": has_more})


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
            user.first_name = request.POST.get("first_name", "").strip()[:150]
            user.last_name = request.POST.get("last_name", "").strip()[:150]
            field = user._meta.get_field("profile_header")
            user.profile_header = request.POST.get("profile_header", "").strip()[
                : field.max_length
            ]
            # Avatar: only accept a known slug; ignore anything else (keep current).
            chosen_avatar = request.POST.get("avatar", "")
            if avatars.is_valid(chosen_avatar):
                user.avatar = chosen_avatar
            # Privacy: a checkbox; present in POST → private, absent → public.
            user.profile_private = bool(request.POST.get("profile_private"))
            user.save(
                update_fields=[
                    "first_name",
                    "last_name",
                    "profile_header",
                    "avatar",
                    "profile_private",
                ]
            )
            about_ok = _save_about(request, user, silent=True)
            _save_questions(request, user, silent=True)
            if about_ok:
                messages.success(request, "Settings saved.")
        elif which == "goals":
            user.goals_enabled = request.POST.get("goals_enabled") == "on"
            user.save(update_fields=["goals_enabled"])
            messages.success(
                request,
                "Goals enabled." if user.goals_enabled else "Goals disabled.",
            )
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
        elif which == "webhooks_enabled":
            # Master switch for outbound film-log webhooks (instant toggle). OFF by
            # default; nothing fires until it's on AND a URL is configured.
            user.webhooks_enabled = request.POST.get("webhooks_enabled") == "on"
            user.save(update_fields=["webhooks_enabled"])
            messages.success(
                request,
                "Webhooks enabled." if user.webhooks_enabled else "Webhooks disabled.",
            )
        elif which == "taste":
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
            messages.success(request, "Taste preferences updated.")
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

    # About Me: current chosen questions (≤2), prefilled into the two slots.
    answer_slots = []
    for a in (
        ProfileAnswer.objects.filter(user=user)
        .select_related("question")
        .order_by("id")[:2]
    ):
        film_title = ""
        if a.question.type == ProfileQuestion.Type.FILM and a.answer_tmdb_id:
            b = movie_basics(a.answer_tmdb_id)
            film_title = b["title"] if b else ""
        answer_slots.append(
            {
                "question_id": a.question_id,
                "type": a.question.type,
                "text": a.answer_text,
                "tmdb_id": a.answer_tmdb_id or "",
                "film_title": film_title,
            }
        )
    while len(answer_slots) < 2:
        answer_slots.append(
            {"question_id": "", "type": "", "text": "", "tmdb_id": "", "film_title": ""}
        )

    from catalog.taste import COLLECTION_TYPES, FOREIGN_CHOICES, decade_labels
    from tracking.registry import groups_for

    decade_opts, _ = decade_labels()

    return render(
        request,
        "settings.html",
        {
            "profile_header_default": PROFILE_HEADER_DEFAULT,
            "profile_header_max": user._meta.get_field("profile_header").max_length,
            "social_rows": social_rows,
            "single_login": sum(1 for r in social_rows if r["connected"]) <= 1,
            # About Me
            "countries": list(countries),  # [(code, name), ...]
            "current_country": user.country.code if user.country else "",
            "birth_year_min": MIN_BIRTH_YEAR,
            "birth_year_max": timezone.now().year - MIN_AGE,
            "profile_questions": list(ProfileQuestion.objects.all()),
            "answer_slots": answer_slots,
            # Avatar picker: [(slug, label), ...] in display order + the current.
            "avatar_options": [
                {"slug": s, "label": lbl} for s, lbl, _svg in avatars.AVATARS
            ],
            "current_avatar": user.avatar,
            # "Things You're Tracking": one collapsible sub-box of activity per type.
            "tracking_groups": groups_for(user),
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


def _home_taste(profile):
    """A user's chosen Taste answers, hydrated for the Home page's card grid:
    film answers → poster + director/year meta; director answers → poster collage."""
    out = []
    answers = (
        TasteAnswer.objects.filter(user=profile)
        .select_related("question")
        .order_by("position")
    )
    for a in answers:
        q = a.question
        if q.type == TasteQuestion.Type.DIRECTOR and a.answer_person_tmdb_id:
            c = _director_collage(a.answer_person_tmdb_id)
            if not c["posters"] and not c["name"]:
                continue
            out.append(
                {
                    "q": q.question,
                    "kind": "person",
                    "title": c["name"],
                    "meta": c["name"],
                    "collage": c["posters"],
                    "link": f"https://www.themoviedb.org/person/{a.answer_person_tmdb_id}",
                }
            )
        elif a.answer_tmdb_id:
            b = movie_basics(a.answer_tmdb_id)
            if not b:
                continue
            meta = " · ".join(
                x for x in [b.get("director"), str(b.get("year") or "")] if x
            )
            out.append(
                {
                    "q": q.question,
                    "kind": "film",
                    "title": b["title"],
                    "meta": meta,
                    "img": b.get("poster_url", ""),
                    "link": b.get("tmdb_url", ""),
                }
            )
    return out


def _home_moments(profile):
    """A user's pinned Moments (youtube id + title + description), in order."""
    return [
        {"vid": m.youtube_id, "title": m.title, "description": m.description}
        for m in profile.moments.all()
    ]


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
    film_collections = {}
    for cf in CollectionFilm.objects.select_related("collection"):
        film_collections.setdefault(cf.film_id, []).append(cf.collection.name)
    return film_value, cent_map, film_collections


def _film_modal_payload(f, rating, maps):
    """Full data-* payload for the shared film modal, for one Film + its rating.
    ``value`` is the film's canon Cinephilia value (0.0 if not in the canon) — the
    Activity diary shows a points chip only when it's > 0."""
    film_value, cent_map, film_collections = maps
    value = film_value.get(f.id, 0.0)
    rating_str = f"{rating:.2f}"
    return {
        "film_id": f.id,
        "title": f.title,
        "poster": f.poster_url,
        "rating": rating_str,
        # rating without the leading zero (".73"), and a band for color-coding the
        # big rating in the log table: high (>=.75) accent, low (<.25) faint, else ink
        "rating_short": rating_str[1:] if rating_str.startswith("0.") else rating_str,
        "rating_band": (
            "high"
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


def _home_watched_groups(profile, maps, shown=50):
    """Every film the user has logged, bucketed into resonance bands (high→low),
    each capped at ``shown`` with the remainder in ``extra`` for the More expander."""
    buckets = [[] for _ in _RATING_BANDS]
    for uf in (
        UserFilm.objects.filter(user=profile)
        .exclude(film__orphaned_via_campaign=True)
        .select_related("film")
        .order_by("-rating", "film__title")
    ):
        r = float(uf.rating)
        for bi, band in enumerate(_RATING_BANDS):
            if band[0] <= r < band[1]:
                buckets[bi].append(_film_modal_payload(uf.film, uf.rating, maps))
                break
    groups = []
    for bi, fl in enumerate(buckets):
        if not fl:
            continue
        _lo, _hi, phrase, rng, bg, text, bed, pattern = _RATING_BANDS[bi]
        groups.append(
            {
                "phrase": phrase,
                "range": rng,
                "bg": bg,
                "text": text,
                "bed": bed,
                "pattern": pattern,
                "total": len(fl),
                "films": fl[:shown],
                "extra": fl[shown:],
                "more": max(0, len(fl) - shown),
            }
        )
    return groups


def _home_log(profile, maps):
    """The Activity log, split into (dated, backdated).

    ``dated`` is every film logged when the user actually watched it, newest
    first — the template shows the first rows as uniform 'blocks' and the rest as
    a month-grouped table. ``backdated`` films (seen long ago, logged later) carry
    no meaningful watch date, so they're kept out of the chronology and rendered
    in their own trailing section. Driven by UserFilm, so non-canon logs appear
    too. Each row carries the shared film-modal payload + the logged date."""
    dated, backdated = [], []
    now = timezone.now()
    for uf in (
        UserFilm.objects.filter(user=profile)
        .exclude(film__orphaned_via_campaign=True)
        .select_related("film")
        .order_by("-created_at")
    ):
        row = _film_modal_payload(uf.film, uf.rating, maps)
        row["logged_dt"] = uf.created_at
        if uf.backdated:
            backdated.append(row)
            continue
        row["month"] = uf.created_at.strftime("%b %Y")  # for the table's month headers
        days = (now - uf.created_at).days
        if days <= 0:
            row["days_ago"] = "Today"
        elif days == 1:
            row["days_ago"] = "1 day ago"
        else:
            row["days_ago"] = f"{days} days ago"
        dated.append(row)
    # Undated films read best alphabetically — there's no chronology to preserve.
    backdated.sort(key=lambda r: r["title"].lower())
    return dated, backdated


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


def _home_badges(profile, seen_ids):
    """The Badges tab, as ``(summary, sections)``.

    ``summary`` is the single shareable plate that sums up the member's whole
    record (generated on demand — it's per-member, not per-collection).
    ``sections`` is one entry per Lens (Movements / Auteurs / Lists), ALWAYS
    present even when empty, listing the stored badge for every Collection in
    that Lens the user has completed."""
    from catalog import badge as badge_art
    from scoring.scoring import get_canon_index

    # The badge names its holder — real first/last name, never the handle.
    member_name = profile.get_full_name().strip() or profile.profile_slug
    idx = get_canon_index()
    sections = [
        {"key": s, "label": lbl, "badges": []}
        for s, lbl in (
            ("movements", "Movements"),
            ("auteurs", "Auteurs"),
            ("lists", "Lists"),
        )
    ]
    by_key = {s["key"]: s for s in sections}
    completed = [
        cid
        for cid, size in idx["coll_size"].items()
        if size and idx["coll_films"][cid] <= seen_ids
    ]
    for c in (
        Collection.objects.filter(id__in=completed)
        .select_related("lens")
        .order_by("name")
    ):
        sec = by_key.get(c.lens.slug if c.lens else "")
        if sec is None:
            continue
        size = idx["coll_size"].get(c.id, 0)
        sec["badges"].append(
            {
                "name": c.name,
                "slug": c.slug,
                "size": size,
                "svg": badge_art.render(c, member_name),
            }
        )
    done_names = [b["name"] for s in sections for b in s["badges"]]
    lens_groups = [
        (s["key"], s["label"], sorted((b["name"] for b in s["badges"]), key=str.lower))
        for s in sections
    ]
    score, _pct = user_score(profile)
    stats = catalog_stats()
    summary = {
        "name": member_name,
        "count": len(done_names),
        "slug": f"cinebrats-{profile.profile_slug}-record",
        "svg": badge_art.generate_summary_badge(
            member_name,
            profile.profile_slug,
            lens_groups,
            len(seen_ids),
            films_total=f"{stats['film_count']:,}",
            score=fmt_points(score),
            score_max=fmt_points(stats["max_score"]),
        ),
    }
    return summary, sections


def _home_completions(profile, seen_ids, maps):
    """The Activity 'Collections Completed' view: every Collection the user has
    fully seen, newest completion first. Completion date = when they logged the
    last (most recent) of its member films. Each row carries the collection's
    total worth (film values + completion bonus), the user's average rating across
    its films, a wide member-poster filmstrip (each poster a film-modal trigger),
    and a link to the collection on /canon."""
    from scoring.scoring import collection_worth, get_canon_index

    idx = get_canon_index()
    completed_cids = [
        cid
        for cid, size in idx["coll_size"].items()
        if size and idx["coll_films"][cid] <= seen_ids
    ]
    if not completed_cids:
        return []

    # One pass over the user's logs → {film_id: UserFilm} (for date + poster).
    user_logs = {
        uf.film_id: uf
        for uf in UserFilm.objects.filter(user=profile).select_related("film")
    }
    metas = {
        c.id: c
        for c in Collection.objects.filter(id__in=completed_cids).select_related("lens")
    }
    now = timezone.now()
    rows = []
    for cid in completed_cids:
        c = metas.get(cid)
        if c is None:
            continue
        member_ids = idx["coll_films"][cid]
        # Member films newest-logged first (all are seen → all in user_logs).
        logs = sorted(
            (user_logs[fid] for fid in member_ids if fid in user_logs),
            key=lambda uf: uf.created_at,
            reverse=True,
        )
        if not logs:
            continue
        done_dt = logs[0].created_at
        # Each poster is a full film-modal trigger; capped so a huge List (e.g.
        # the spine) can't balloon a row — the strip clips to fit anyway.
        strip = [_film_modal_payload(uf.film, uf.rating, maps) for uf in logs[:30]]
        ratings = [float(uf.rating) for uf in logs]
        avg = sum(ratings) / len(ratings)
        worth = collection_worth(idx, cid)
        days = (now - done_dt).days
        if days <= 0:
            days_ago = "Today"
        elif days == 1:
            days_ago = "1 day ago"
        else:
            days_ago = f"{days} days ago"
        rows.append(
            {
                "title": c.name,
                "slug": c.slug,
                "lens": c.lens.name if c.lens else "",
                "size": len(member_ids),
                "points": fmt_points(worth),
                "avg": f"{avg:.2f}",
                "avg_band": ("high" if avg >= 0.75 else "low" if avg < 0.25 else "mid"),
                "strip": strip,
                "done_dt": done_dt,
                "days_ago": days_ago,
                "month": done_dt.strftime("%b %Y"),
            }
        )
    rows.sort(key=lambda r: r["done_dt"], reverse=True)
    return rows


def home_page_mock(request):
    # Login-required (enforced by the default-deny middleware — not in
    # PUBLIC_URL_NAMES), so the page always renders the signed-in user's own data.
    profile = request.user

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
    log_dated, log_backdated = _home_log(profile, maps)
    badge_summary, badge_sections = _home_badges(profile, seen_ids)
    # Whole-number score + max for the compact top-metric (decimals dropped so the
    # "N of M" pair fits without overflow); commas kept. Elsewhere use fmt_points.
    score_int = f"{round(score):,}"
    max_score_int = f"{round(stats['max_score']):,}"
    canon_seen_count = len(seen_ids & set(maps[0]))
    films_this_year = (
        UserFilm.objects.filter(user=profile, created_at__year=timezone.now().year)
        .exclude(film__orphaned_via_campaign=True)
        .count()
    )

    return render(
        request,
        "home_page.html",
        {
            "profile_user": profile,
            "display_name": profile.get_full_name() or profile.profile_slug,
            "profile_header": profile.profile_header or PROFILE_HEADER_DEFAULT,
            "handle": profile.profile_slug,
            "is_owner": (
                request.user.is_authenticated and request.user.pk == profile.pk
            ),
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
                f"{UserFilm.objects.filter(user=profile).exclude(film__orphaned_via_campaign=True).aggregate(a=Avg('rating'))['a']:.2f}"
                if seen_ids
                else None
            ),
            "about_age": profile.age_decade,
            "about_location": about_location,
            "about_socials": about_socials,
            "about_bio": profile.bio,
            "home_nav": [
                "Taste",
                "All Films",
                "Activity",
                "Tracks",
                "Canon Progress",
                "Badges",
            ],
            "badge_summary": badge_summary,
            "badge_sections": badge_sections,
            "taste": _home_taste(profile),
            "moments": _home_moments(profile),
            "decades": _home_decades(profile),
            "watched_groups": _home_watched_groups(profile, maps),
            "log": log_dated,
            "log_backdated": log_backdated,
            "completions": _home_completions(profile, seen_ids, maps),
            "top_ten": _home_top_ten(profile),
        },
    )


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
