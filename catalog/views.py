import json
import random
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from math import sqrt
from urllib.parse import quote_plus

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Avg, Count, Prefetch, ProtectedError, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.safestring import mark_safe
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST
from django.views.generic import TemplateView
from django.views.generic.edit import CreateView, DeleteView, UpdateView

from accounts.models import RATING_MAX, RATING_MIN, Goal, UserFilm
from scoring.scoring import goal_progress, user_numbers

from .forms import CollectionForm, LensForm
from .models import Collection, CollectionFilm, Film, Lens

SETTINGS_URL = reverse_lazy("settings_overview")


# Rotating hero media for the landing page's left frame. Each entry is a
# public-domain film still or clip; one is picked at random per page load.
HERO_MEDIA = [
    {
        "kind": "image",
        "src": "img/caligari.jpg",
        "credit": "The Cabinet of Dr. Caligari · 1920",
        "alt": "Conrad Veidt as Cesare in The Cabinet of Dr. Caligari, 1920",
        "focus": "32% 26%",
    },
    {
        "kind": "video",
        "src": "media/popeye.mp4",
        "credit": "Popeye the Sailor Meets Sinbad the Sailor · 1936",
        "alt": "A scene from Popeye the Sailor Meets Sinbad the Sailor, 1936",
        "focus": "50% 40%",
    },
]


class HomeView(TemplateView):
    """Public marketing landing. Signed-in members are sent to /home."""

    template_name = "home.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect("canon")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["hero"] = random.choice(HERO_MEDIA)
        reel = []
        for f in Film.objects.prefetch_related("memberships__collection"):
            names = [m.collection.name for m in f.memberships.all()]
            reel.append({
                "t": f.title,
                "y": f.release_date.year,
                "c": random.choice(names) if names else "",
            })
        ctx["reel_films"] = reel
        return ctx


# --- Navigation pattern mockups (/nav/<pattern>/) --------------------------


class NavDemoView(TemplateView):
    """Throwaway: three primary-navigation patterns to compare, over the real
    Lens → Collection tree. Remove once a pattern is chosen."""

    template_name = "nav/demo.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        order = {"movements": 0, "auteurs": 1, "lists": 2, "genres": 3, "periods": 4}
        lenses = sorted(
            Lens.objects.prefetch_related("collections"),
            key=lambda L: order.get(L.slug, 9),
        )
        ctx["lenses"] = [
            {
                "name": L.name,
                "collections": [
                    {"name": c.name,
                     "url": "/lab/" if c.slug == "all_time_greatest" else "#"}
                    for c in sorted(L.collections.all(), key=lambda c: c.name)
                ],
            }
            for L in lenses
        ]
        ctx["pattern"] = kwargs.get("pattern", "drawer")
        return ctx


# --- Decorative top-bar mockups (/deco/<name>/) ----------------------------


class DecoDemoView(TemplateView):
    """Throwaway: cinema-motif decorations for the top bar's open space,
    one per page. Remove once a direction is chosen."""

    template_name = "deco/demo.html"

    def get_context_data(self, **kwargs):
        import math
        import random

        ctx = super().get_context_data(**kwargs)
        ctx["deco"] = kwargs.get("deco", "leader")
        # soundtrack waveform bar heights (deterministic shape)
        ctx["bars"] = [
            min(100, 20 + int(42 * abs(math.sin(i * 0.7)) + 34 * abs(math.sin(i * 0.27 + 1))))
            for i in range(60)
        ]
        # movie-barcode stripe opacities (seeded → reproducible)
        rnd = random.Random(11)
        ctx["stripes"] = [round(rnd.uniform(0.05, 0.3), 2) for _ in range(110)]
        return ctx


# --- Discover: browse the canon by Lens → Collection (/discover/) ----------

_LENS_ORDER = {"lists": 0, "movements": 1, "auteurs": 2, "genres": 3, "periods": 4}

# Greyscale shades for the canon spectrum bands — kept monochrome so color is
# reserved for the per-Lens chips. Cycled across Collections; adjacent shades
# alternate dark/light to stay distinct.
_BAND_COLORS = [
    "#2d2d2d", "#5a5a5a", "#404040", "#676767", "#343434", "#4e4e4e",
    "#616161", "#292929", "#565656", "#3b3b3b", "#6a6a6a", "#474747",
]

# One signature color per Lens (drawn from the spectrum palette), used wherever
# a Lens is shown as a name-chip.
_LENS_COLORS = {
    "movements": "#a34a2e",  # rust
    "auteurs": "#7d4f9e",    # purple
    "lists": "#e08a2e",      # gold
    "genres": "#2f7a8c",     # teal
    "periods": "#3f8f5b",    # green
}


# Muted gray backdrops for the Lens header chips — one distinct (warm) gray per
# Lens, so the header reads quieter than the saturated per-Lens accents above.
_LENS_HEADER_GRAYS = {
    "lists": "#b0aa9e",       # light warm gray
    "movements": "#837d72",   # mid warm gray
    "auteurs": "#5f5a51",     # dark warm gray
    "genres": "#6f6a61",
    "periods": "#4f4b43",
}


def _readable_text(hexcolor):
    """Ink or canvas — whichever reads on the given background. Keeps the Lens
    title legible whether its accent is light (gold) or dark (navy/purple)."""
    h = hexcolor.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return "#1a1712" if (0.299 * r + 0.587 * g + 0.114 * b) > 140 else "#f4f3f1"


def _description_body(description):
    """The editorial body of a Collection ``description`` — anything before a
    legacy "### Sources" section (sources now live in the ``sources`` field)."""
    return (description or "").partition("### Sources")[0].strip()


# Spell out small counts as words for the "My Goals" summary line (max goals is
# 3, so this only ever needs the low integers).
_NUM_WORDS = ["zero", "one", "two", "three", "four", "five"]


def _num_word(n):
    return _NUM_WORDS[n] if 0 <= n < len(_NUM_WORDS) else str(n)


def _director_last(director):
    """Last name of the first credited director (e.g. 'François Truffaut' ->
    'Truffaut', 'F. W. Murnau' -> 'Murnau'). '' if unknown."""
    first = (director or "").split(",")[0].strip()
    return first.split()[-1] if first else ""


@method_decorator(ensure_csrf_cookie, name="dispatch")
class DiscoverView(TemplateView):
    """The browse hub: every Lens and its Collections, live from the catalog.
    Built Collection pages link through; the rest are placeholders for now."""

    template_name = "discover.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        # Canon-wide figures: every film with ≥1 real membership, and the score
        # ceiling (Σ √centrality over all of them).
        cent_rows = list(
            Film.objects.annotate(
                k=Count("memberships", filter=Q(memberships__is_honorable_mention=False))
            ).filter(k__gt=0).values_list("id", "k")
        )
        film_count = len(cent_rows)
        max_score = sum(sqrt(k) for _, k in cent_rows)

        # This user's global standing across the whole canon.
        user = self.request.user
        seen_count, seen_score, goal_progress = 0, 0.0, "—"
        seen_ids = set()
        seen_ratings = {}
        goal_col_ids = set()
        rating_count, rating_avg = 0, None
        if user.is_authenticated:
            user_films = UserFilm.objects.filter(user=user)
            seen_ratings = {
                fid: f"{r:.2f}"
                for fid, r in user_films.values_list("film_id", "rating")
            }
            seen_ids = set(seen_ratings)
            # The user's overall average rating — surfaced on the log slider once
            # they've rated enough films to make an average meaningful (>= 10).
            rating_count = len(seen_ids)
            if rating_count:
                avg = user_films.aggregate(a=Avg("rating"))["a"]
                rating_avg = round(float(avg), 2) if avg is not None else None
            for fid, k in cent_rows:
                if fid in seen_ids:
                    seen_count += 1
                    seen_score += sqrt(k)

            # Progress toward goals: films seen across the Collections set as goals.
            goal_col_ids = set(Goal.objects.filter(user=user).values_list("collection_id", flat=True))
            if goal_col_ids:
                goal_film_ids = set(
                    CollectionFilm.objects.filter(
                        collection_id__in=goal_col_ids, is_honorable_mention=False
                    ).values_list("film_id", flat=True)
                )
                goal_progress = (
                    f"{round(100 * len(goal_film_ids & seen_ids) / len(goal_film_ids))}%"
                    if goal_film_ids else "0%"
                )

        # Canon spectrum: each Collection a color band (width ∝ √films), grouped
        # by Lens with a bracket labelled "<Lens> · <films>". Group weight = Σ of
        # its bands' weights, so the brackets line up with their bands.
        lenses = sorted(
            Lens.objects.prefetch_related("collections__memberships"),
            key=lambda L: _LENS_ORDER.get(L.slug, 9),
        )
        bands, groups, ci = [], [], 0
        for lens in lenses:
            g_w, g_n, start = 0.0, 0, len(bands)
            for col in sorted(lens.collections.all(), key=lambda c: c.name):
                n = sum(1 for m in col.memberships.all() if not m.is_honorable_mention)
                if not n:
                    continue
                bands.append({
                    "name": col.name, "films": n, "weight": round(sqrt(n), 4),
                    "color": _BAND_COLORS[ci % len(_BAND_COLORS)],
                })
                g_w += sqrt(n)
                g_n += n
                ci += 1
            if len(bands) > start:
                groups.append({"lens": lens.name, "films": g_n, "weight": round(g_w, 4)})

        # Every browsable Lens with its Collections. Each Collection gets an
        # abstract mosaic of its member films (title tiles + tiny posters,
        # reshuffled per load) plus the seen/points figures. Lenses render in
        # _LENS_ORDER, each carrying its own accent color from _LENS_COLORS.
        cent_map = dict(cent_rows)

        # Every film -> the (real-membership) collections it belongs to, so the
        # film modal can list the *other* collections each film appears in.
        film_collections = defaultdict(list)
        for cf in (CollectionFilm.objects.filter(is_honorable_mention=False)
                   .select_related("collection", "collection__lens")):
            lens_name = cf.collection.lens.name
            lens_sing = lens_name[:-1] if lens_name.endswith("s") else lens_name
            film_collections[cf.film_id].append(
                (cf.collection_id, f"{cf.collection.name} ({lens_sing})")
            )

        # "My Goals" box: one column per goal slot (up to MAX_GOALS). Each SET
        # goal recommends the OLDEST film in its Collection; each unfilled slot
        # renders a placeholder. Shown for any signed-in user (empty slots and
        # all); goals are added/removed from the Collection cards below.
        def _film_payload(f, m):
            return {
                "film_id": f.id,
                "seen": f.id in seen_ids,
                "rating": seen_ratings.get(f.id, ""),
                "poster_url": f.poster_url,
                "title": f.title,
                "alt": f.alternate_title or "",
                "director": f.director or "",
                "country": f.country or "",
                "year": f.release_date.year if f.release_date else "",
                "centrality": cent_map.get(f.id, 1),
                "justification": m.justification or "",
                "tmdb_url": f.tmdb_url,
                "reviews_url": f.reviews_url,
                "trailer_url": f.trailer_search_url,
                "analysis_url": f.analysis_search_url,
                "watch_url": f.watch_url,
                "collections_json": json.dumps(
                    [name for (cid, name) in film_collections.get(f.id, [])],
                    ensure_ascii=False,
                ),
            }

        goal_columns = []
        goals_desc = ""
        goals_full = False
        goal_recs = {}
        if user.is_authenticated:
            # Per Collection: the recommendation is the OLDEST film the user has
            # NOT yet seen. ``goal_recs`` ships each Collection's films ordered by
            # date (as ids) so the client can re-pick the oldest-unseen live —
            # right after a film is logged — without a page reload.
            recs = {}
            for col in Collection.objects.all():
                mems = list(col.memberships.filter(is_honorable_mention=False)
                            .select_related("film"))
                ordered = sorted(mems, key=lambda m: m.film.release_date or date.max)
                total = len(mems)
                seen_ct = sum(1 for m in mems if m.film_id in seen_ids)
                unseen = [m for m in ordered if m.film_id not in seen_ids]
                rec_m = unseen[0] if unseen else None
                # Points earned by completing this Collection = the film points
                # (Σ √centrality) over every real member, i.e. what seeing the
                # whole Collection is worth. (Completion bonus is deferred.)
                earned = sum(cent_map.get(m.film_id, 1) ** 0.5 for m in mems)
                recs[col.pk] = {
                    "name": col.name,
                    "pct": round(100 * seen_ct / total) if total else 0,
                    "film": _film_payload(rec_m.film, rec_m) if rec_m else None,
                    "films": [str(m.film_id) for m in ordered],
                    "earned": f"{earned:.2f}",
                }
            goal_recs = {
                str(pk): {"name": r["name"], "films": r["films"]}
                for pk, r in recs.items()
            }
            # Stable Goal #1/#2/#3 ordering by Collection name.
            held = sorted(goal_col_ids, key=lambda cid: recs[cid]["name"])
            for i in range(MAX_GOALS):
                if i < len(held):
                    rec = recs[held[i]]
                    column = {"filled": True, "num": i + 1, "id": held[i],
                              "coll_name": rec["name"], "coll_pct": rec["pct"],
                              "earned": rec["earned"],
                              "has_film": bool(rec["film"])}
                    if rec["film"]:
                        column.update(rec["film"])
                    goal_columns.append(column)
                else:
                    goal_columns.append({"filled": False, "num": i + 1})
            set_n = len(goal_col_ids)
            rem_n = MAX_GOALS - set_n
            goals_full = set_n >= MAX_GOALS
            # Spelled-out counts wrapped in an accent chip so they pop. Values
            # come from the fixed _num_word list, so marking this safe is fine.
            def _num_chip(n):
                return f'<span class="goals__num">{_num_word(n)}</span>'
            goals_desc = mark_safe(
                f"You have set {_num_chip(set_n)} goal{'' if set_n == 1 else 's'} "
                f"and have {_num_chip(rem_n)} remaining "
                f"goal{'' if rem_n == 1 else 's'} open to fill."
            )

        lens_blocks = []
        for lens in lenses:
            lens_color = _LENS_COLORS.get(lens.slug, "#9e1b1b")
            lens_singular = lens.name[:-1] if lens.name.endswith("s") else lens.name
            cols = []
            for col in sorted(lens.collections.all(), key=lambda c: c.name):
                # Every member film as a title tile, in chronological order.
                mems = list(
                    col.memberships.filter(is_honorable_mention=False)
                    .select_related("film")
                    .order_by("film__release_date", "film__title")
                )
                tiles = []
                for m in mems:
                    f = m.film
                    seen = m.film_id in seen_ids
                    in_colls = [name for (cid, name) in film_collections.get(m.film_id, [])]
                    tiles.append({
                        "film_id": f.id,
                        "title": f.title,
                        "seen": seen,
                        "rating": seen_ratings.get(f.id, ""),
                        "collections_json": json.dumps(in_colls, ensure_ascii=False),
                        # tiny (w92) poster — decorative texture on the tile itself
                        "poster": f"https://image.tmdb.org/t/p/w92{f.poster_path}" if f.poster_path else "",
                        # everything the film modal needs (mirrors the /lab film row)
                        "alt": f.alternate_title or "",
                        "director": f.director or "",
                        "country": f.country or "",
                        "year": f.release_date.year,
                        "centrality": cent_map.get(m.film_id, 1),
                        "justification": m.justification or "",
                        "poster_url": f.poster_url,
                        "tmdb_url": f.tmdb_url,
                        "reviews_url": f.reviews_url,
                        "trailer_url": f.trailer_search_url,
                        "analysis_url": f.analysis_search_url,
                        "watch_url": f.watch_url,
                    })
                seen_n = sum(1 for t in tiles if t["seen"])

                # Modal metrics bar — which metrics depends on the Lens.
                years = [m.film.release_date.year for m in mems]
                directors, countries = set(), set()
                for m in mems:
                    directors.update(d.strip() for d in (m.film.director or "").split(",") if d.strip())
                    countries.update(cc.strip() for cc in (m.film.country or "").split(",") if cc.strip())
                metrics = [
                    {"label": "Films in Collection", "value": len(mems)},
                    {"label": "Span", "value": f"{min(years)}–{max(years)}" if years else "—"},
                ]
                if lens.slug in ("lists", "movements"):
                    metrics += [
                        {"label": "Directors", "value": len(directors)},
                        {"label": "Countries", "value": len(countries)},
                    ]
                if lens.slug == "lists":
                    metrics.append({"label": "Sources", "value": len(col.sources)})

                # Movements get the same outbound "perspectives" link Auteurs
                # have — a video-essay/analysis search for the movement.
                if lens.slug == "movements":
                    metrics.append({
                        "label": "Analysis",
                        "value": f"Perspectives on {col.name}",
                        "href": (
                            "https://www.youtube.com/results?search_query="
                            + quote_plus(f"{col.name} film movement analysis")
                        ),
                    })

                # Auteur dossiers get an extra metric — how many of this
                # auteur's films also appear in at least one other Collection.
                # Small, but a genuine "cross-canon reach" signal that's
                # otherwise invisible in the dossier.
                is_auteur = (lens.slug == "auteurs")
                if is_auteur:
                    film_ids = [m.film_id for m in mems]
                    other_memberships = (
                        CollectionFilm.objects
                        .filter(film_id__in=film_ids)
                        .exclude(collection_id=col.pk)
                    )
                    other_films_ct = (
                        other_memberships
                        .values_list("film_id", flat=True).distinct().count()
                    )
                    # The distinct OTHER Collections those films also live in —
                    # for the hover tooltip.
                    other_col_names = list(
                        other_memberships
                        .order_by("collection__name")
                        .values_list("collection__name", flat=True).distinct()
                    )
                    metrics.append({
                        "label": "Films in Other Collections",
                        "value": other_films_ct,
                        "tip": other_col_names,
                    })
                    # Analysis metric — a link out to a YouTube search for
                    # video-essay-style analyses of the auteur's filmography.
                    # The label copy uses just the surname (last space-token)
                    # so it reads editorial rather than clinical.
                    parts = col.name.strip().split()
                    surname = parts[-1] if parts else col.name
                    possessive = surname + ("'" if surname.endswith("s") else "'s")
                    metrics.append({
                        "label": "Analysis",
                        "value": f"Perspectives on {possessive} Filmography",
                        "href": (
                            "https://www.youtube.com/results?search_query="
                            + quote_plus(f"{col.name} films analysis")
                        ),
                    })

                # Poster montage for the modal — a random sample of member-film
                # posters (which show is randomized when more exist than fit).
                # Up to 16 candidates; JS then shows as many as fill the space.
                poster_films = [m.film for m in mems if m.film.poster_path]
                posters = [
                    "https://image.tmdb.org/t/p/w185" + f.poster_path
                    for f in random.sample(poster_films, min(len(poster_films), 16))
                ]

                cols.append({
                    "id": col.pk,
                    "slug": col.slug,
                    "name": col.name,
                    "icon_svg": col.icon_svg,
                    "short_description": col.short_description,
                    "desc_body": _description_body(col.description),
                    "metrics": metrics,
                    "posters": posters,
                    "is_auteur": is_auteur,
                    # Only the Lists lens supports sources.
                    "source_links": col.sources if lens.slug == "lists" else [],
                    "tiles": tiles,
                    "seen": seen_n,
                    "not_seen": len(tiles) - seen_n,
                    "is_goal": col.pk in goal_col_ids,
                    "lens_singular": lens_singular,
                    "lens_color": lens_color,
                })
            header_gray = _LENS_HEADER_GRAYS.get(lens.slug, "#736e64")
            lens_blocks.append({
                "name": lens.name,
                "desc": lens.description.strip(),
                "color": header_gray,
                "title_color": _readable_text(header_gray),
                "collections": cols,
            })

        ctx.update({
            "lens_count": Lens.objects.count(),
            "collection_count": Collection.objects.count(),
            "film_count": film_count,
            "lens_blocks": lens_blocks,
            "seen_count": seen_count,
            "not_yet_seen": film_count - seen_count,
            "points_to_earn": f"{max_score - seen_score:.2f}",
            "goal_progress": goal_progress,
            "goal_columns": goal_columns,
            "goals_desc": goals_desc,
            "goals_full": goals_full,
            "rating_count": rating_count,
            "rating_avg": rating_avg,
            "goal_recs": goal_recs,
            "goal_max": MAX_GOALS,
            "bands": bands,
            "groups": groups,
        })
        return ctx


# Max Collections a user may hold as goals at once (enforced here, not in the
# DB — a per-user row-count cap can't be a column constraint). See CLAUDE.md.
MAX_GOALS = 3


@login_required
@require_POST
def toggle_goal(request, collection_id):
    """Add or remove a Collection from the user's goals (max ``MAX_GOALS``).
    AJAX endpoint returning the new state; the /canon buttons drive it."""
    col = get_object_or_404(Collection, pk=collection_id)
    goal = Goal.objects.filter(user=request.user, collection=col).first()
    if goal:
        goal.delete()
        in_goals = False
    else:
        if Goal.objects.filter(user=request.user).count() >= MAX_GOALS:
            return JsonResponse(
                {"ok": False, "error": "limit", "max": MAX_GOALS}, status=409
            )
        Goal.objects.create(user=request.user, collection=col)
        in_goals = True
    return JsonResponse({
        "ok": True,
        "in_goals": in_goals,
        "goal_count": Goal.objects.filter(user=request.user).count(),
        "max": MAX_GOALS,
        "goal_progress": goal_progress(request.user),
    })


@login_required
@require_POST
def log_film(request, film_id):
    """Log (mark seen) a Film for the current user with a resonance ``rating``.

    Upserts the user's ``UserFilm`` row. ``rating`` may be any value in [0, 1];
    it's quantized to two decimals (the slider's granularity) and range-checked
    before it reaches the DB constraint. AJAX endpoint driven by the film modal."""
    film = get_object_or_404(Film, pk=film_id)
    try:
        rating = Decimal(str(request.POST.get("rating", ""))).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return JsonResponse({"ok": False, "error": "bad_rating"}, status=400)
    if not (RATING_MIN <= rating <= RATING_MAX):
        return JsonResponse({"ok": False, "error": "bad_rating"}, status=400)
    _, created = UserFilm.objects.update_or_create(
        user=request.user, film=film, defaults={"rating": rating},
    )
    agg = UserFilm.objects.filter(user=request.user).aggregate(
        n=Count("id"), a=Avg("rating"),
    )
    resp = {
        "ok": True,
        "created": created,
        "rating": str(rating),
        "title": film.title,
        "log_count": agg["n"],
        "log_avg": round(float(agg["a"]), 2) if agg["a"] is not None else None,
    }
    resp.update(user_numbers(request.user))   # score, pct, seen/not-seen, etc.
    return JsonResponse(resp)


@login_required
@require_POST
def unlog_film(request, film_id):
    """Remove the user's log (the ``UserFilm`` seen record + rating) for a Film.
    Idempotent — a no-op if it wasn't logged. AJAX endpoint driven by the film
    modal's "Unlog" action; returns the recomputed figures so the page updates."""
    film = get_object_or_404(Film, pk=film_id)
    UserFilm.objects.filter(user=request.user, film=film).delete()
    resp = {"ok": True, "title": film.title}
    resp.update(user_numbers(request.user))
    return JsonResponse(resp)


# --- Collection page prototype (/lab/) -------------------------------------


class LabView(TemplateView):
    """Prototype Collection page, in the Swiss data-viz style. Renders the
    'Greatest Films of All Time' List — every member film, in chronological
    order — with live data. Standalone layout (no shared gutter)."""

    template_name = "lab/canon.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        col = Collection.objects.select_related("lens").get(
            lens__slug="lists", slug="all_time_greatest"
        )
        memberships = list(
            col.memberships.filter(is_honorable_mention=False)
            .select_related("film")
            .order_by("film__release_date", "film__title")
        )

        # This user's seen set for these films — drives the progress figures and
        # the seen/not-seen filter. Anonymous visitors have seen nothing.
        user = self.request.user
        seen_ids = set()
        if user.is_authenticated:
            seen_ids = set(
                UserFilm.objects.filter(
                    user=user, film_id__in=[m.film_id for m in memberships]
                ).values_list("film_id", flat=True)
            )

        # Each member film's centrality = its real memberships across the whole
        # catalog (≥1). >1 means it recurs in other Collections — worth flagging.
        cent = dict(
            Film.objects.filter(id__in=[m.film_id for m in memberships])
            .annotate(k=Count("memberships", filter=Q(memberships__is_honorable_mention=False)))
            .values_list("id", "k")
        )
        films = [
            {
                "film": m.film,
                "just": m.justification,
                "centrality": cent.get(m.film_id, 1),
                "seen": m.film_id in seen_ids,
                "decade": (m.film.release_date.year // 10) * 10,
            }
            for m in memberships
        ]

        # Progress: films seen / not seen, and the Cinephilia points this user
        # would gain by finishing the Collection (Σ √centrality over unseen films
        # — film points only; the completion bonus is deferred).
        seen_count = sum(1 for f in films if f["seen"])
        points_to_gain = sum(sqrt(f["centrality"]) for f in films if not f["seen"])

        # Masthead facts + filter option lists, all derived.
        years = [m.film.release_date.year for m in memberships]
        directors, countries = set(), set()
        for m in memberships:
            directors.update(d.strip() for d in (m.film.director or "").split(",") if d.strip())
            countries.update(c.strip() for c in (m.film.country or "").split(",") if c.strip())
        decades = [{"value": d, "label": f"{d}s"} for d in sorted({(y // 10) * 10 for y in years})]

        ctx.update({
            "collection": col,
            # Singular label for the Lens ("Lists" → "List", "Auteurs" → "Auteur").
            "lens_singular": col.lens.name[:-1] if col.lens.name.endswith("s") else col.lens.name,
            "desc_body": _description_body(col.description),
            # Only the Lists lens supports sources.
            "source_links": col.sources if col.lens.slug == "lists" else [],
            "films": films,
            "film_count": len(films),
            "year_min": min(years) if years else None,
            "year_max": max(years) if years else None,
            "director_count": len(directors),
            "country_count": len(countries),
            "filter_countries": sorted(countries),
            "filter_directors": sorted(directors),
            "filter_decades": decades,
            "seen_count": seen_count,
            "unseen_count": len(memberships) - seen_count,
            "points_to_gain": f"{points_to_gain:.2f}",
        })
        return ctx


class SettingsOverview(TemplateView):
    template_name = "settings/overview.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["lenses"] = Lens.objects.order_by("name").prefetch_related(
            Prefetch("collections", queryset=Collection.objects.order_by("name"))
        )
        return ctx


# --- Lenses ---------------------------------------------------------------


class LensCreate(CreateView):
    model = Lens
    form_class = LensForm
    template_name = "settings/lens_form.html"
    success_url = SETTINGS_URL


class LensUpdate(UpdateView):
    model = Lens
    form_class = LensForm
    template_name = "settings/lens_form.html"
    success_url = SETTINGS_URL


class LensDelete(DeleteView):
    model = Lens
    template_name = "settings/lens_confirm_delete.html"
    success_url = SETTINGS_URL

    def form_valid(self, form):
        # Collections FK to Lens is on_delete=PROTECT, so deleting a Lens that
        # still has Collections raises ProtectedError. Surface it cleanly.
        try:
            return super().form_valid(form)
        except ProtectedError:
            messages.error(
                self.request,
                f"Can’t delete “{self.object}”: it still has Collections. "
                "Delete or move them first.",
            )
            return redirect(SETTINGS_URL)


# --- Collections ----------------------------------------------------------


class CollectionCreate(CreateView):
    model = Collection
    form_class = CollectionForm
    template_name = "settings/collection_form.html"
    success_url = SETTINGS_URL

    def get_initial(self):
        initial = super().get_initial()
        lens_id = self.request.GET.get("lens")
        if lens_id:
            initial["lens"] = lens_id
        return initial


class CollectionUpdate(UpdateView):
    model = Collection
    form_class = CollectionForm
    template_name = "settings/collection_form.html"
    success_url = SETTINGS_URL

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        memberships = self.object.memberships.select_related("film").order_by(
            "film__release_date"
        )
        ctx["members"] = memberships.filter(is_honorable_mention=False)
        ctx["honorable_mentions"] = memberships.filter(is_honorable_mention=True)
        return ctx


class CollectionDelete(DeleteView):
    model = Collection
    template_name = "settings/collection_confirm_delete.html"
    success_url = SETTINGS_URL
