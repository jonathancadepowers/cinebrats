import json
import re

from allauth.socialaccount.models import SocialAccount
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db.models import Avg, Count, Max, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from django.views.generic import TemplateView
from django_countries import countries

from accounts.models import (
    IMDB_NAME_ID_RE,
    LETTERBOXD_USERNAME_RE,
    MIN_BIRTH_YEAR,
    TWITTER_HANDLE_RE,
    Goal,
    ProfileAnswer,
    ProfileQuestion,
    UserFilm,
)
from catalog.models import Collection, CollectionFilm, Film
from catalog.tmdb import (
    hydrate_favorites,
    movie_basics,
    person_imdb_id,
    search_movie,
    search_person,
)
from scoring.scoring import (
    catalog_index, catalog_stats, percentile_and_tier, user_score,
)
from scoring.timeline import user_timeline

# Social providers CineBrats supports, in display order.
SOCIAL_PROVIDERS = [("google", "Google"), ("apple", "Apple")]

# Minimum age to record a birth year on the profile (used to bound the input).
MIN_AGE = 13


@login_required
@require_POST
def onboarding_dismiss(request):
    """Close the onboarding toast for good: mark it dismissed (state 5, terminal —
    the toast no longer renders). Driven by the X on the state-4 toast."""
    request.user.onboarding_state = 5
    request.user.save(update_fields=["onboarding_state"])
    if request.headers.get("x-requested-with"):
        return JsonResponse({"ok": True})
    return redirect(request.POST.get("next") or "/")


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
        results.append({
            "tmdb_id": tid,
            "title": m.get("title") or m.get("original_title") or "",
            "year": (m.get("release_date") or "")[:4],
            "poster_url": f"https://image.tmdb.org/t/p/w92{poster}" if poster else "",
            "in_top": tid in used,
        })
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
            return JsonResponse({"ok": False, "error": "duplicate", "at": i + 1}, status=409)
    basics = movie_basics(tmdb_id)   # resolves + caches; None => unusable id
    if not basics:
        return JsonResponse({"ok": False, "error": "unresolved"}, status=404)
    slots[pos - 1] = tmdb_id
    _fav_save(request.user, slots)
    complete = _top_ten_complete(request.user)
    return JsonResponse({
        "ok": True, "position": pos, "film": basics,
        "top_ten_complete": complete,
        # regenerate the cinematic aesthetic whenever a complete Top Ten changes
        # (and only while the user is in auto mode)
        "aesthetic_should_regenerate": complete and request.user.cinematic_aesthetic_auto,
    })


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
    return JsonResponse({
        "ok": True, "position": pos,
        "top_ten_complete": _top_ten_complete(request.user),
    })


@login_required
@require_POST
def aesthetic_generate(request):
    """Regenerate the current user's Cinematic Aesthetic from their Top Ten via
    Anthropic and store it. Called by the profile after a complete-Top-Ten change
    (the client shows a "Generating…" state while this runs). Owner-only, auto-
    mode only — a manual aesthetic is never overwritten here."""
    from ai.aesthetic import generate_aesthetic_text

    user = request.user
    if not user.cinematic_aesthetic_auto:
        return JsonResponse({"ok": False, "error": "manual"}, status=400)
    if not _top_ten_complete(user):
        return JsonResponse({"ok": False, "error": "incomplete"}, status=400)
    try:
        text = generate_aesthetic_text(user)
    except Exception:
        return JsonResponse({"ok": False, "error": "failed"}, status=502)
    if not text:
        return JsonResponse({"ok": False, "error": "empty"}, status=502)
    user.cinematic_aesthetic = text
    user.save(update_fields=["cinematic_aesthetic"])
    return JsonResponse({"ok": True, "aesthetic": text})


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
        results.append({
            "tmdb_id": pid,
            "name": p.get("name") or "",
            "known_for": ", ".join(known),
            "img": f"https://image.tmdb.org/t/p/w45{profile_path}" if profile_path else "",
        })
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
    (0.75, 1.001, "Deep Resonance",   "1.00 – 0.75", "#eee4c7", "#1a1712", "#d8ca9e", "cross"),
    (0.50, 0.75,  "Strong Resonance", "0.75 – 0.50", "#f2f0ea", "#1a1712", "#d3d0ca", "grid"),
    (0.25, 0.50,  "Faint Resonance",  "0.50 – 0.25", "#f2f0ea", "#1a1712", "#d3d0ca", "hatch"),
    (0.00, 0.25,  "Little Resonance", "0.25 – 0.00", "#f2f0ea", "#1a1712", "#d3d0ca", "dots"),
]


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
        # onboarding step 3 -> 4: owner reaches their own profile for the first time
        # (state 4 = the same "explore" toast, now closeable via an X)
        if (self.request.user.is_authenticated
                and self.request.user.pk == profile.pk
                and self.request.user.onboarding_state == 3):
            self.request.user.onboarding_state = 4
            self.request.user.save(update_fields=["onboarding_state"])

        score, score_pct = user_score(profile)   # score_pct: % of catalog max
        stats = catalog_stats()
        max_score = stats["max_score"]
        # standing among all members (percentile + named tier), from the cache
        tier_top_pct, tier_ahead_pct, tier_label = percentile_and_tier(profile, score)
        seen_ids = set(
            UserFilm.objects.filter(user=profile).values_list("film_id", flat=True)
        )
        # Each film's centrality = its count of real (non-honorable) memberships.
        cent_map = dict(
            Film.objects.annotate(
                k=Count("memberships")
            ).values_list("id", "k")
        )
        # Per-film Cinephilia value (for the "points" shown in the film modal).
        film_value = catalog_index()["value"]
        completed = 0
        completed_collections = []
        for col in Collection.objects.select_related("lens").order_by("name"):
            members = list(
                col.memberships.select_related("film")
            )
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
            completed_collections.append({
                "name": col.name,
                "slug": col.slug,
                "lens": lens_name[:-1] if lens_name.endswith("s") else lens_name,
                "date": completed_at,
                "film_count": n,
                "years": span,
                "points": f"{points:.2f}",
                "posters": posters,
            })

        # One column per goal SLOT (1..3 = MAX_GOALS), mirroring /canon's My Goals:
        # a filled tile where the user holds a goal, an empty "pick one" placeholder
        # where they don't. Suppressed entirely if the user has turned Goals off.
        goal_columns = []
        if profile.goals_enabled:
            goals_by_slot = {
                g.slot: g for g in
                Goal.objects.filter(user=profile).select_related("collection")
            }
            for slot in range(1, 4):   # 3 goal slots (catalog.views.MAX_GOALS)
                g = goals_by_slot.get(slot)
                if not g:
                    goal_columns.append({"num": slot, "empty": True})
                    continue
                col = g.collection
                member_ids = set(col.memberships.values_list("film_id", flat=True))
                pct = round(100 * len(member_ids & seen_ids) / len(member_ids)) if member_ids else 0
                goal_columns.append({
                    "num": slot, "empty": False, "name": col.name,
                    "slug": col.slug, "icon_svg": col.icon_svg, "pct": pct,
                    "film_count": len(member_ids),
                })

        # Every watched film, bucketed into resonance bands (high → low). Only
        # non-empty bands are shown.
        # film_id -> collection names it belongs to (for the modal's "Collections:")
        film_collections = {}
        for cf in (
            CollectionFilm.objects
            .select_related("collection")
        ):
            film_collections.setdefault(cf.film_id, []).append(cf.collection.name)

        buckets = [[] for _ in _RATING_BANDS]
        for uf in (
            UserFilm.objects.filter(user=profile)
            .select_related("film")
            .order_by("-rating", "film__title")
        ):
            r = float(uf.rating)
            for bi, band in enumerate(_RATING_BANDS):
                if band[0] <= r < band[1]:
                    f = uf.film
                    buckets[bi].append({
                        "film_id": f.id,
                        "title": f.title,
                        "poster": f.poster_url,
                        "rating": f"{uf.rating:.2f}",
                        # Not a collection context → the modal shows the overview.
                        "desc": f.overview,
                        "points": f"{film_value.get(f.id, 0.0):.2f}",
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
                    })
                    break
        watched_groups = []
        for bi, films in enumerate(buckets):
            if not films:
                continue
            _lo, _hi, phrase, rng, bg, text, bed, pattern = _RATING_BANDS[bi]
            watched_groups.append({
                "phrase": phrase, "range": rng, "bg": bg, "text": text,
                "bed": bed, "pattern": pattern, "films": films,
            })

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
            b for b in [profile.region.strip(),
                        (profile.country.name if profile.country else "")] if b
        )
        about_questions = []
        for a in (ProfileAnswer.objects.filter(user=profile)
                  .select_related("question").order_by("id")[:2]):
            url = ""
            if a.question.type == ProfileQuestion.Type.FILM and a.answer_tmdb_id:
                b = movie_basics(a.answer_tmdb_id)
                value = b["title"] if b else ""
                url = b["tmdb_url"] if b else ""   # links the film to its TMDB page
            else:
                value = a.answer_text
            if value:
                about_questions.append(
                    {"label": a.question.question, "value": value, "url": url}
                )

        timeline_rows, timeline_has_more = user_timeline(profile, page=1)

        ctx.update({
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
            "score": f"{score:.2f}",
            "max_score": f"{max_score:.2f}",
            "pct": score_pct,   # score as % of the catalog maximum
            "tier_label": tier_label,
            "tier_top_pct": tier_top_pct,
            "tier_ahead_pct": tier_ahead_pct,
            "films_count": len(seen_ids),
            "canon_film_count": stats["film_count"],        # total films in the canon
            "collections_completed": completed,
            "collection_count": stats["collection_count"],  # total collections
            "cinematic_aesthetic": profile.cinematic_aesthetic,
            # aesthetic box state: show the placeholder when there's no text, or
            # (in auto mode) while the Top Ten isn't complete yet.
            "aesthetic_auto": profile.cinematic_aesthetic_auto,
            "aesthetic_top_ten_complete": _top_ten_complete(profile),
            "aesthetic_placeholder": (
                not profile.cinematic_aesthetic
                or (profile.cinematic_aesthetic_auto and not _top_ten_complete(profile))
            ),
            "goal_columns": goal_columns,
            "completed_collections": completed_collections,
            # for the shared film modal's "my avg rating" marker
            "rating_count": len(seen_ids),
            "rating_avg": (
                f"{UserFilm.objects.filter(user=profile).aggregate(a=Avg('rating'))['a']:.2f}"
                if seen_ids else None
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
        })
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


@require_GET
def profile_timeline(request, slug):
    """JSON page of a profile's score timeline (the "Load more" endpoint)."""
    from django.template.defaultfilters import date as date_filter

    User = get_user_model()
    profile = get_object_or_404(User, profile_slug=slug)
    try:
        page = int(request.GET.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    rows, has_more = user_timeline(profile, page=page)
    for r in rows:
        r["when"] = date_filter(r["when"], "M j, Y")
    return JsonResponse({"rows": rows, "has_more": has_more, "page": page})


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


def _save_about(request, user):
    """Validate + persist the About Me fields. Rejects the whole submission (no
    partial save) and flashes each problem if anything is invalid."""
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
        ("twitter_handle", _normalize_twitter(request.POST.get("twitter")),
         TWITTER_HANDLE_RE, "Twitter/X handle"),
        ("letterboxd_username", _normalize_letterboxd(request.POST.get("letterboxd")),
         LETTERBOXD_USERNAME_RE, "Letterboxd username"),
        ("imdb_id", _normalize_imdb(request.POST.get("imdb")),
         IMDB_NAME_ID_RE, "IMDb id (like nm0000093)"),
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
        return
    user.save(update_fields=[
        "birth_year", "country", "region",
        "twitter_handle", "letterboxd_username", "imdb_id", "website_url",
    ])
    messages.success(request, "About Me updated.")


def _save_questions(request, user):
    """Replace the user's chosen profile questions (≤2) from two slot inputs.
    Skips empty/incomplete slots and silently drops a duplicate question."""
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
    messages.success(request, "Profile questions updated.")


@login_required(login_url="/")
def account_settings(request):
    """/settings — account-level preferences. One page, several small forms
    distinguished by a hidden ``form`` field."""
    user = request.user
    if request.method == "POST":
        which = request.POST.get("form")
        if which == "name":
            user.first_name = request.POST.get("first_name", "").strip()[:150]
            user.last_name = request.POST.get("last_name", "").strip()[:150]
            user.save(update_fields=["first_name", "last_name"])
            messages.success(request, "Name updated.")
        elif which == "header":
            field = user._meta.get_field("profile_header")
            user.profile_header = request.POST.get("profile_header", "").strip()[
                : field.max_length
            ]
            user.save(update_fields=["profile_header"])
            messages.success(request, "Profile header updated.")
        elif which == "goals":
            user.goals_enabled = request.POST.get("goals_enabled") == "on"
            user.save(update_fields=["goals_enabled"])
            messages.success(
                request,
                "Goals enabled." if user.goals_enabled else "Goals disabled.",
            )
        elif which == "onboarding":
            try:
                state = int(request.POST.get("onboarding_state", ""))
            except (TypeError, ValueError):
                state = None
            if state in (0, 1, 2, 3, 4, 5):
                user.onboarding_state = state
                user.save(update_fields=["onboarding_state"])
                messages.success(request, f"Onboarding state set to {state}.")
            else:
                messages.error(request, "Invalid onboarding state.")
        elif which == "aesthetic":
            auto = request.POST.get("aesthetic_auto") == "on"
            if auto:
                # turn auto ON and regenerate now from the Top Ten (if complete)
                user.cinematic_aesthetic_auto = True
                if _top_ten_complete(user):
                    from ai.aesthetic import generate_aesthetic_text
                    try:
                        user.cinematic_aesthetic = generate_aesthetic_text(user)
                        user.save(update_fields=["cinematic_aesthetic",
                                                 "cinematic_aesthetic_auto"])
                        messages.success(request, "Auto-generation on — your aesthetic "
                                         "was regenerated from your Top Ten.")
                    except Exception:
                        user.save(update_fields=["cinematic_aesthetic_auto"])
                        messages.error(request, "Auto-generation on, but the write-up "
                                       "couldn't be generated just now.")
                else:
                    user.save(update_fields=["cinematic_aesthetic_auto"])
                    messages.success(request, "Auto-generation on. Complete your Top "
                                     "Ten to generate your aesthetic.")
            else:
                # manual: save the edited text and stop auto-regenerating
                user.cinematic_aesthetic = request.POST.get(
                    "cinematic_aesthetic", "").strip()
                user.cinematic_aesthetic_auto = False
                user.save(update_fields=["cinematic_aesthetic",
                                         "cinematic_aesthetic_auto"])
                messages.success(request, "Cinematic aesthetic saved (manual mode).")
        elif which == "about":
            _save_about(request, user)
        elif which == "questions":
            _save_questions(request, user)
        return redirect("account_settings")

    connected = {sa.provider: sa for sa in SocialAccount.objects.filter(user=user)}
    social_rows = []
    for pid, label in SOCIAL_PROVIDERS:
        sa = connected.get(pid)
        detail = ""
        if sa:
            detail = (sa.extra_data.get("email") or sa.extra_data.get("name")
                      or sa.uid or "")
        social_rows.append({
            "id": pid,
            "label": label,
            "connected": sa is not None,
            "detail": detail,
            "since": sa.date_joined if sa else None,
            "connect_url": f"/accounts/{pid}/login/?process=connect",
        })

    # About Me: current chosen questions (≤2), prefilled into the two slots.
    answer_slots = []
    for a in (ProfileAnswer.objects.filter(user=user)
              .select_related("question").order_by("id")[:2]):
        film_title = ""
        if a.question.type == ProfileQuestion.Type.FILM and a.answer_tmdb_id:
            b = movie_basics(a.answer_tmdb_id)
            film_title = b["title"] if b else ""
        answer_slots.append({
            "question_id": a.question_id,
            "type": a.question.type,
            "text": a.answer_text,
            "tmdb_id": a.answer_tmdb_id or "",
            "film_title": film_title,
        })
    while len(answer_slots) < 2:
        answer_slots.append(
            {"question_id": "", "type": "", "text": "", "tmdb_id": "", "film_title": ""}
        )

    return render(request, "settings.html", {
        "profile_header_default": PROFILE_HEADER_DEFAULT,
        "profile_header_max": user._meta.get_field("profile_header").max_length,
        "social_rows": social_rows,
        "single_login": sum(1 for r in social_rows if r["connected"]) <= 1,
        # About Me
        "countries": list(countries),   # [(code, name), ...]
        "current_country": user.country.code if user.country else "",
        "birth_year_min": MIN_BIRTH_YEAR,
        "birth_year_max": timezone.now().year - MIN_AGE,
        "profile_questions": list(ProfileQuestion.objects.all()),
        "answer_slots": answer_slots,
    })
