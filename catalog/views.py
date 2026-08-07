import json
import random
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import groupby
from urllib.parse import quote_plus

from django.contrib.auth.decorators import login_required
from django.db.models import Avg, Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.utils.decorators import method_decorator
from django.utils.safestring import mark_safe
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST
from django.views.generic import TemplateView

from accounts.models import RATING_MAX, RATING_MIN, Goal, UserFilm
from scoring.scoring import (
    catalog_index,
    collection_worth,
    fmt_points,
    goal_progress,
    points_to_finish,
    user_numbers,
    user_totals,
)

from .models import Collection, CollectionFilm, Film, HeroImage, Lens

# Rotating hero media for the landing page's left frame. These are the built-in,
# committed public-domain stills/clips (referenced as static files). Admins can
# upload more via the staff console (catalog.HeroImage); both sources are merged
# into one rotation and one is picked at random per page load — see HomeView.
HERO_MEDIA = [
    {
        "kind": "image",
        "src": "img/caligari.jpg",
        "credit": "The Cabinet of Dr. Caligari · 1920",
        "alt": "Conrad Veidt as Cesare in The Cabinet of Dr. Caligari, 1920",
        "focus": "32% 26%",
        "source": "https://publicdomainreview.org/collection/the-cabinet-of-dr-caligari-1920/",
    },
    {
        "kind": "video",
        "src": "media/popeye.mp4",
        "credit": "Popeye the Sailor Meets Sinbad the Sailor · 1936",
        "alt": "A scene from Popeye the Sailor Meets Sinbad the Sailor, 1936",
        "focus": "50% 40%",
        "source": "https://archive.org/details/popeye-the-sailor-meets-sindbad-the-sailor-1936",
    },
    {
        "kind": "video",
        "src": "media/dud-leaves-home.mp4",
        "credit": "Us Fellers: Dud Leaves Home · 1919",
        "alt": "A scene from the animated short Us Fellers: Dud Leaves Home, 1919",
        "focus": "50% 50%",
        "source": "https://www.loc.gov/item/00694010/",
    },
]


# Canonical public-domain films (pre-1929) for the homepage modal's phase-1
# deck. Rendered as stylized cards, not photographic posters — TMDB imagery may
# not be shown on public pages, and these titles are safely in the public domain.
PD_FILMS = [
    {
        "title": "The Cabinet of Dr. Caligari",
        "year": 1920,
        "poster": "img/posters/caligari.svg",
    },
    {"title": "Nosferatu", "year": 1922, "poster": "img/posters/nosferatu.svg"},
    {
        "title": "Battleship Potemkin",
        "year": 1925,
        "poster": "img/posters/potemkin.svg",
    },
    {"title": "The General", "year": 1926, "poster": "img/posters/general.svg"},
    {"title": "Metropolis", "year": 1927, "poster": "img/posters/metropolis.svg"},
]


def pitch_modal_context():
    """Context the reusable "What is CineBrats?" pitch modal
    (``partials/_pitch_modal.html``) needs — its phase-1 poster deck and phase-2
    Collections mosaic. Used by the marketing homepage and by any page that shows
    the learn-more toast for logged-out visitors (Canon, Guide).

    ``pitch_films`` are public-domain stills (TMDB imagery is barred on marketing
    surfaces by its license), rendered as stylized poster cards, never hotlinked.
    """
    return {
        "pitch_films": PD_FILMS,
        "pitch_collections": [
            {"name": c.name, "lens": c.lens.slug if c.lens_id else ""}
            for c in Collection.objects.select_related("lens").all()[:80]
        ],
    }


class HomeView(TemplateView):
    """Public marketing landing. Signed-in members are sent to /home."""

    template_name = "home.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect("canon")
        return super().dispatch(request, *args, **kwargs)

    def _hero_candidates(self):
        """Built-in stills/clips (static) plus active admin-uploaded banners
        (media), each normalized to a ready-to-render dict with a resolved
        ``url`` so the template needs no {% static %} / media branching."""
        out = [
            {
                "kind": m["kind"],
                "url": static(m["src"]),
                "credit": m["credit"],
                "alt": m["alt"],
                "focus": m["focus"],
                "credit_color": m.get("credit_color", ""),
            }
            for m in HERO_MEDIA
        ]
        out.extend(
            {
                "kind": "image",
                "url": h.image.url,
                "credit": h.credit,
                "alt": h.alt or h.credit,
                "focus": h.focus or "50% 50%",
                "credit_color": h.credit_color,
            }
            for h in HeroImage.objects.filter(is_active=True)
        )
        return out

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["hero"] = random.choice(self._hero_candidates())
        reel = []
        for f in Film.objects.filter(orphaned_via_campaign=False).prefetch_related(
            "memberships__collection"
        ):
            names = [m.collection.name for m in f.memberships.all()]
            reel.append(
                {
                    "t": f.title,
                    "y": f.release_date.year,
                    "c": random.choice(names) if names else "",
                }
            )
        ctx["reel_films"] = reel
        ctx.update(pitch_modal_context())
        return ctx


# --- Navigation pattern mockups (/nav/<pattern>/) --------------------------


class NavDemoView(TemplateView):
    """Throwaway: three primary-navigation patterns to compare, over the real
    Lens → Collection tree. Remove once a pattern is chosen."""

    template_name = "nav/demo.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        order = {"movements": 0, "auteurs": 1, "lists": 2}
        lenses = sorted(
            Lens.objects.prefetch_related("collections"),
            key=lambda L: order.get(L.slug, 9),
        )
        ctx["lenses"] = [
            {
                "name": L.name,
                "collections": [
                    {
                        "name": c.name,
                        "url": "/lab/" if c.slug == "all_time_greatest" else "#",
                    }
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
            min(
                100,
                20
                + int(42 * abs(math.sin(i * 0.7)) + 34 * abs(math.sin(i * 0.27 + 1))),
            )
            for i in range(60)
        ]
        # movie-barcode stripe opacities (seeded → reproducible)
        rnd = random.Random(11)
        ctx["stripes"] = [round(rnd.uniform(0.05, 0.3), 2) for _ in range(110)]
        return ctx


# --- Discover: browse the canon by Lens → Collection (/discover/) ----------

_LENS_ORDER = {"lists": 0, "movements": 1, "auteurs": 2, "genres": 3, "periods": 4}
# Retired from the old five-lens design — the canon uses only Movements /
# Auteurs / Lists now, so /canon never renders these (nor counts them).
_RETIRED_LENS_SLUGS = ("genres", "periods")


def _collection_sort_name(name, lens_slug):
    """The key a collection sorts by: an Auteur's name IS a director, so sort by
    LAST name; everything else sorts by its full name. Case-insensitive."""
    if lens_slug == "auteurs" and name.split():
        return name.split()[-1].lower()
    return name.lower()


# Logger "Show films from" dropdown: within the Lists group the spine sorts first
# (starred), then these two editorial anchors, then everything else alphabetically.
# Presentation-only ordering (no DB display-order column — see CLAUDE.md).
_LIST_TOP_SLUGS = (
    "beyond-250-the-rest-of-the-greatest-films-of-all-t",  # Beyond 250
    "greatest-films-of-the-21st-century-so-far",  # 21st Century (So Far)
)


def _logger_filter_key(c):
    """Sort key for the Logger filter dropdown: group by Lens, then — inside Lists
    — spine, Beyond 250, 21st Century, then alphabetical; other lenses alphabetical."""
    lens_rank = _LENS_ORDER.get(c.lens.slug, 9)
    if c.lens.slug == "lists":
        if c.is_spine:
            sub = (0, "")
        elif c.slug in _LIST_TOP_SLUGS:
            sub = (1 + _LIST_TOP_SLUGS.index(c.slug), "")
        else:
            sub = (9, _collection_sort_name(c.name, c.lens.slug))
    else:
        sub = (0, _collection_sort_name(c.name, c.lens.slug))
    return (lens_rank, sub)


# One signature color per Lens (drawn from the spectrum palette), used wherever
# a Lens is shown as a name-chip.
_LENS_COLORS = {
    "movements": "#a34a2e",  # rust
    "auteurs": "#7d4f9e",  # purple
    "lists": "#e08a2e",  # gold
}


# Muted gray backdrops for the Lens header chips — one distinct (warm) gray per
# Lens, so the header reads quieter than the saturated per-Lens accents above.
_LENS_HEADER_GRAYS = {
    "lists": "#b0aa9e",  # light warm gray
    "movements": "#837d72",  # mid warm gray
    "auteurs": "#5f5a51",  # dark warm gray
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


# Resonance-rating tiers (0–1 scale) → a short word chip. The 0.00/0.50/1.00
# anchors mirror the logger's rating guide; the in-between tiers interpolate.
_RATING_TIERS = (
    (0.20, "Overrated", "overrated"),
    (0.40, "Lacking", "lacking"),
    (0.60, "Solid", "solid"),
    (0.80, "Classic", "classic"),
    (1.01, "Canonized", "canonized"),
)


def _rating_tier(value):
    """(label, key) for a 0–1 resonance rating (compared on the 2-decimal
    displayed value so the word always matches the number shown on hover). The
    key drives the chip's color + icon."""
    v = round(float(value), 2)
    for hi, label, key in _RATING_TIERS:
        if v < hi:
            return label, key
    return _RATING_TIERS[-1][1], _RATING_TIERS[-1][2]


def collection_films_context(collection, user):
    """The metrics-bar + per-film-row context for a collection page. Shared by
    ``CollectionDetailView`` and the ``collection_films`` live-refresh endpoint,
    so the film section can be re-rendered on its own after a campaign enacts
    (adding/removing a film) without a page reload."""
    from scoring.scoring import get_canon_index

    # Films in the collection, with community reach (# who've seen it) and the
    # community's average resonance rating, ordered oldest-first.
    films = list(
        Film.objects.filter(memberships__collection=collection)
        .distinct()
        .annotate(
            seen_count=Count("seen_by", distinct=True),
            avg_rating=Avg("seen_by__rating"),
        )
        .order_by("release_date", "title")
    )

    # Metrics bar figures.
    years = [f.release_date.year for f in films if f.release_date]
    directors, countries = set(), set()
    for f in films:
        for name in (f.director or "").split(","):
            if name.strip():
                directors.add(name.strip())
        for name in (f.country or "").split(","):
            if name.strip():
                countries.add(name.strip())

    if years:
        lo, hi = min(years), max(years)
        span = str(lo) if lo == hi else f"{lo}–{hi}"  # en dash
    else:
        span = "—"  # em dash placeholder

    lens_name = collection.lens.name
    # Per-film rows: the shared modal payload (so the title opens the standard
    # modal) plus community reach/rating and the viewer's own seen/rating.
    my = {}
    if user.is_authenticated:
        my = {
            uf.film_id: uf.rating
            for uf in UserFilm.objects.filter(user=user, film__in=[f.id for f in films])
        }
    idx = get_canon_index()
    film_ids = [f.id for f in films]
    coll_map, _ = _logger_collections(film_ids)
    # Clean collection names per film (no lens suffix) for the Collections
    # column's count + hover list.
    coll_names = defaultdict(list)
    for cf in (
        CollectionFilm.objects.filter(film_id__in=film_ids)
        .select_related("collection")
        .order_by("collection__name")
    ):
        coll_names[cf.film_id].append(cf.collection.name)
    rows = []
    for f in films:
        my_rating = my.get(f.id)
        row = _modal_payload(
            f,
            idx,
            coll_map,
            rating=my_rating if my_rating is not None else "",
            seen=f.id in my,
        )
        row["seen_count"] = f.seen_count
        row["avg_rating"] = f"{f.avg_rating:.2f}" if f.avg_rating is not None else ""
        if f.avg_rating is not None:
            row["avg_label"], row["avg_key"] = _rating_tier(f.avg_rating)
        else:
            row["avg_label"], row["avg_key"] = "", ""
        row["my_rating"] = f"{my_rating:.2f}" if my_rating is not None else ""
        if my_rating is not None:
            row["my_label"], row["my_key"] = _rating_tier(my_rating)
        else:
            row["my_label"], row["my_key"] = "", ""
        row["collection_names"] = coll_names[f.id]
        row["collection_count"] = len(coll_names[f.id])
        rows.append(row)

    # Full editorial description (minus the Sources section) shown above the
    # films — first paragraph by default, the rest behind a toggle. desc_has_more
    # (>1 paragraph) decides whether the toggle button renders.
    desc_body = _description_body(collection.description)
    return {
        "collection": collection,
        "desc_body": desc_body,
        "desc_has_more": len([p for p in desc_body.split("\n\n") if p.strip()]) > 1,
        "meta": {
            "films_count": len(films),
            "span": span,
            "directors": len(directors),
            "countries": len(countries),
            "sources": len(collection.sources or []),
        },
        "analysis_url": (
            "https://www.youtube.com/results?search_query="
            + quote_plus(f"{collection.name} cinema analysis")
        ),
        # The last metric differs by Lens: Movements/Auteurs get an ANALYSIS link
        # ("Perspectives on this Movement/Auteur"); Lists get a SOURCES count.
        "lens_singular": lens_name[:-1] if lens_name.endswith("s") else lens_name,
        "is_list": collection.lens.slug == "lists",
        "film_rows": rows,
        # On an Auteur collection every film shares the one director, so showing
        # it per-row is redundant — omit it (the row subline becomes just the year).
        "hide_director": collection.lens.slug == "auteurs",
    }


def collection_films(request, collection_slug):
    """Re-render just the metrics-bar + films-table region for one collection, so
    the page can refresh it in place after a campaign enacts. Member-only via the
    default-deny middleware; returns the region HTML as JSON."""
    collection = get_object_or_404(
        Collection.objects.select_related("lens"), slug=collection_slug
    )
    html = render_to_string(
        "partials/_collection_films.html",
        collection_films_context(collection, request.user),
        request=request,
    )
    return JsonResponse({"html": html})


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CollectionDetailView(TemplateView):
    """A single Collection's page at /c/<collection_slug>/ (the slug is globally
    unique, so it resolves to exactly one collection). Shows the collection's
    metadata plus a row per member film (each title opens the shared film modal).
    ``ensure_csrf_cookie`` so the modal's log/rate POST works when opened here."""

    template_name = "collection_detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        collection = get_object_or_404(
            Collection.objects.select_related("lens"),
            slug=self.kwargs["collection_slug"],
        )
        ctx["collection"] = collection
        # Metrics bar + per-film rows (shared with the live-refresh endpoint).
        ctx.update(collection_films_context(collection, self.request.user))

        # Community campaigns panel (active campaigns + create affordance). Local
        # import: campaigns.views imports catalog.models, so keep it out of module load.
        from campaigns.views import campaign_panel_context

        ctx.update(campaign_panel_context(collection, self.request.user))
        return ctx


@method_decorator(ensure_csrf_cookie, name="dispatch")
class DiscoverView(TemplateView):
    """The browse hub: every Lens and its Collections, live from the catalog.
    Built Collection pages link through; the rest are placeholders for now."""

    template_name = "discover.html"

    def get_context_data(self, **kwargs):
        from ops.models import Setting

        ctx = super().get_context_data(**kwargs)

        # Hero title: one at random from the editable pool (Settings), per load.
        ctx["disco_title"] = Setting.choice(
            "canon_hero_titles", "Film is Obsession with Light"
        )

        # Canon-wide figures: the scoring engine's precomputed per-film values,
        # the ceiling, and each film's raw membership count (for display).
        idx = catalog_index()
        cent_map = idx["centrality"]
        film_count = len(idx["film_ids"])
        max_score = idx["max_score"]

        # This user's global standing across the whole canon.
        user = self.request.user
        seen_count, seen_score, goal_progress = 0, 0.0, "—"
        collections_completed = 0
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
            totals = user_totals(user, idx, seen_ids)
            seen_count = totals["seen_count"]
            seen_score = totals["score"]
            collections_completed = totals["collections_completed"]

            # Progress toward goals: films seen across the Collections set as goals.
            goal_col_ids = set(
                Goal.objects.filter(user=user).values_list("collection_id", flat=True)
            )
            if goal_col_ids:
                goal_film_ids = set(
                    CollectionFilm.objects.filter(
                        collection_id__in=goal_col_ids
                    ).values_list("film_id", flat=True)
                )
                goal_progress = (
                    f"{round(100 * len(goal_film_ids & seen_ids) / len(goal_film_ids))}%"
                    if goal_film_ids
                    else "0%"
                )

        # Every browsable Lens with its Collections. Each Collection gets an
        # abstract mosaic of its member films (title tiles + tiny posters,
        # reshuffled per load) plus the seen/points figures. Lenses render in
        # _LENS_ORDER, each carrying its own accent color from _LENS_COLORS.
        # Every film -> the (real-membership) collections it belongs to, so the
        # film modal can list the *other* collections each film appears in.
        film_collections = defaultdict(list)
        for cf in CollectionFilm.objects.select_related(
            "collection", "collection__lens"
        ):
            lens_name = cf.collection.lens.name
            lens_sing = lens_name[:-1] if lens_name.endswith("s") else lens_name
            film_collections[cf.film_id].append(
                {
                    "name": f"{cf.collection.name} ({lens_sing})",
                    "slug": cf.collection.slug,
                }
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
                "desc": (m.justification or "").strip() or f.overview,
                "points": fmt_points(idx["value"].get(f.id, 0.0)),
                "tmdb_url": f.tmdb_url,
                "reviews_url": f.reviews_url,
                "trailer_url": f.trailer_search_url,
                "analysis_url": f.analysis_search_url,
                "watch_url": f.watch_url,
                "collections_json": json.dumps(
                    film_collections.get(f.id, []), ensure_ascii=False
                ),
            }

        goal_columns = []
        goals_desc = ""
        goals_full = False
        goal_recs = {}
        held = []
        if user.is_authenticated:
            # Per Collection: the recommendation is the OLDEST film the user has
            # NOT yet seen. ``goal_recs`` ships each Collection's films ordered by
            # date (as ids) so the client can re-pick the oldest-unseen live —
            # right after a film is logged — without a page reload.
            recs = {}
            for col in Collection.objects.all():
                mems = list(col.memberships.select_related("film"))
                ordered = sorted(mems, key=lambda m: m.film.release_date or date.max)
                total = len(mems)
                seen_ct = sum(1 for m in mems if m.film_id in seen_ids)
                unseen = [m for m in ordered if m.film_id not in seen_ids]
                rec_m = unseen[0] if unseen else None
                # What completing this Collection is worth: the value of all its
                # films plus the completion bonus (see scoring.collection_worth).
                earned = collection_worth(idx, col.pk)
                recs[col.pk] = {
                    "name": col.name,
                    "slug": col.slug,
                    "pct": round(100 * seen_ct / total) if total else 0,
                    "film": _film_payload(rec_m.film, rec_m) if rec_m else None,
                    "films": [str(m.film_id) for m in ordered],
                    "earned": fmt_points(earned),
                }
            goal_recs = {
                str(pk): {"name": r["name"], "slug": r["slug"], "films": r["films"]}
                for pk, r in recs.items()
            }
            # Fixed slots: each goal holds its 1..MAX_GOALS slot until released,
            # so a removed goal leaves an empty slot and the others don't shift.
            slot_map = dict(
                Goal.objects.filter(user=user).values_list("slot", "collection_id")
            )
            for i in range(1, MAX_GOALS + 1):
                cid = slot_map.get(i)
                if cid is not None:
                    rec = recs[cid]
                    column = {
                        "filled": True,
                        "num": i,
                        "id": cid,
                        "coll_name": rec["name"],
                        "coll_slug": rec["slug"],
                        "coll_pct": rec["pct"],
                        "earned": rec["earned"],
                        "has_film": bool(rec["film"]),
                    }
                    if rec["film"]:
                        column.update(rec["film"])
                    goal_columns.append(column)
                else:
                    goal_columns.append({"filled": False, "num": i})
            # For the client: slot i-1 holds a collection id, or null if empty.
            held = [slot_map.get(i) for i in range(1, MAX_GOALS + 1)]
            set_n = len(goal_col_ids)
            rem_n = MAX_GOALS - set_n
            goals_full = set_n >= MAX_GOALS

            # Spelled-out counts wrapped in an accent chip so they pop. Values
            # come from the fixed _num_word list, so marking this safe is fine.
            def _num_chip(n):
                return f'<span class="goals__num">{_num_word(n)}</span>'

            if set_n == 0:
                goals_desc = mark_safe(
                    "I have not yet set any goals. A goal declares my "
                    "intention to complete a Collection."
                )
            else:
                # Films watched across the set goals (union; honorable mentions
                # excluded, per goal_film_ids above).
                goal_total = len(goal_film_ids)
                goal_seen = len(goal_film_ids & seen_ids)
                scope = "within my goal" if set_n == 1 else "across my goals"
                progress = f" I've watched <strong>{goal_seen}</strong> of <strong>{goal_total}</strong> films {scope}."
                if set_n >= MAX_GOALS:
                    goals_desc = mark_safe(
                        f"I've set {_num_chip(set_n)} goals." + progress
                    )
                else:
                    goals_desc = mark_safe(
                        f"I've set {_num_chip(set_n)} goal{'' if set_n == 1 else 's'}. "
                        f"I can set {_num_chip(rem_n)} more." + progress
                    )
        else:
            # Guest mode: ship recs for EVERY Collection (any can become a goal) so
            # the My Goals box renders client-side off CBGuest's local goals. The
            # columns/slots/desc are built in the browser (goal_columns stays []).
            for col in Collection.objects.all():
                ordered = sorted(
                    col.memberships.select_related("film"),
                    key=lambda m: m.film.release_date or date.max,
                )
                goal_recs[str(col.pk)] = {
                    "name": col.name,
                    "slug": col.slug,
                    "films": [str(m.film_id) for m in ordered],
                }
            held = [None] * MAX_GOALS

        # Every browsable Lens (in _LENS_ORDER), with its Collections prefetched.
        lenses = sorted(
            Lens.objects.exclude(slug__in=_RETIRED_LENS_SLUGS).prefetch_related(
                "collections__memberships"
            ),
            key=lambda L: _LENS_ORDER.get(L.slug, 9),
        )
        lens_blocks = []
        for lens in lenses:
            lens_color = _LENS_COLORS.get(lens.slug, "#9e1b1b")
            lens_singular = lens.name[:-1] if lens.name.endswith("s") else lens.name
            cols = []
            lens_film_ids = set()  # distinct real-member films across the lens
            # spine collection first (Lists lens only), then alphabetical
            for col in sorted(
                lens.collections.all(), key=lambda c: (not c.is_spine, c.name)
            ):
                # Every member film as a title tile, in chronological order.
                mems = list(
                    col.memberships.select_related("film").order_by(
                        "film__release_date", "film__title"
                    )
                )
                tiles = []
                for m in mems:
                    f = m.film
                    seen = m.film_id in seen_ids
                    in_colls = film_collections.get(m.film_id, [])
                    tiles.append(
                        {
                            "film_id": f.id,
                            "title": f.title,
                            "seen": seen,
                            "rating": seen_ratings.get(f.id, ""),
                            "collections_json": json.dumps(
                                in_colls, ensure_ascii=False
                            ),
                            # tiny (w92) poster — decorative texture on the tile itself
                            "poster": f"https://image.tmdb.org/t/p/w92{f.poster_path}"
                            if f.poster_path
                            else "",
                            # everything the film modal needs (mirrors the /lab film row)
                            "alt": f.alternate_title or "",
                            "director": f.director or "",
                            "country": f.country or "",
                            "year": f.release_date.year,
                            "centrality": cent_map.get(m.film_id, 1),
                            "desc": (m.justification or "").strip() or f.overview,
                            "points": fmt_points(idx["value"].get(f.id, 0.0)),
                            "poster_url": f.poster_url,
                            "tmdb_url": f.tmdb_url,
                            "reviews_url": f.reviews_url,
                            "trailer_url": f.trailer_search_url,
                            "analysis_url": f.analysis_search_url,
                            "watch_url": f.watch_url,
                        }
                    )
                seen_n = sum(1 for t in tiles if t["seen"])
                lens_film_ids.update(t["film_id"] for t in tiles)

                # Modal metrics bar — which metrics depends on the Lens.
                years = [m.film.release_date.year for m in mems]
                directors, countries = set(), set()
                for m in mems:
                    directors.update(
                        d.strip()
                        for d in (m.film.director or "").split(",")
                        if d.strip()
                    )
                    countries.update(
                        cc.strip()
                        for cc in (m.film.country or "").split(",")
                        if cc.strip()
                    )
                metrics = [
                    {"label": "Films in Collection", "value": len(mems)},
                    {
                        "label": "Span",
                        "value": f"{min(years)}–{max(years)}" if years else "—",
                    },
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
                    metrics.append(
                        {
                            "label": "Analysis",
                            "value": f"Perspectives on {col.name}",
                            "href": (
                                "https://www.youtube.com/results?search_query="
                                + quote_plus(f"{col.name} film movement analysis")
                            ),
                        }
                    )

                # Auteur dossiers get an extra metric — how many of this
                # auteur's films also appear in at least one other Collection.
                # Small, but a genuine "cross-canon reach" signal that's
                # otherwise invisible in the dossier.
                is_auteur = lens.slug == "auteurs"
                if is_auteur:
                    film_ids = [m.film_id for m in mems]
                    other_memberships = CollectionFilm.objects.filter(
                        film_id__in=film_ids
                    ).exclude(collection_id=col.pk)
                    other_films_ct = (
                        other_memberships.values_list("film_id", flat=True)
                        .distinct()
                        .count()
                    )
                    # The distinct OTHER Collections those films also live in —
                    # for the hover tooltip.
                    other_col_names = list(
                        other_memberships.order_by("collection__name")
                        .values_list("collection__name", flat=True)
                        .distinct()
                    )
                    metrics.append(
                        {
                            "label": "Films in Other Collections",
                            "value": other_films_ct,
                            "tip": other_col_names,
                        }
                    )
                    # Analysis metric — a link out to a YouTube search for
                    # video-essay-style analyses of the auteur's filmography.
                    # The label copy uses just the surname (last space-token)
                    # so it reads editorial rather than clinical.
                    parts = col.name.strip().split()
                    surname = parts[-1] if parts else col.name
                    possessive = surname + ("'" if surname.endswith("s") else "'s")
                    metrics.append(
                        {
                            "label": "Analysis",
                            "value": f"Perspectives on {possessive} Filmography",
                            "href": (
                                "https://www.youtube.com/results?search_query="
                                + quote_plus(f"{col.name} films analysis")
                            ),
                        }
                    )

                # Poster montage for the modal — a random sample of member-film
                # posters (which show is randomized when more exist than fit).
                # Up to 16 candidates; JS then shows as many as fill the space.
                poster_films = [m.film for m in mems if m.film.poster_path]
                posters = [
                    "https://image.tmdb.org/t/p/w185" + f.poster_path
                    for f in random.sample(poster_films, min(len(poster_films), 16))
                ]

                cols.append(
                    {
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
                        # Collection-level filter/sort data (client-side controls,
                        # shown once a lens has enough collections). Decades come from
                        # the already-loaded member films; sort_name is the last name
                        # for an Auteur (its name IS a director), the full name otherwise.
                        "decades": sorted({(y // 10) * 10 for y in years}),
                        "completed": seen_n == len(tiles) and seen_n > 0,
                        "sort_name": _collection_sort_name(
                            col.name, "auteurs" if is_auteur else ""
                        ),
                        "min_year": min(years) if years else 0,
                        "max_year": max(years) if years else 0,
                        # average release year across the collection's films (drives
                        # the "Release Date" sort); Collection.created_at drives "Add Date"
                        "avg_year": round(sum(years) / len(years)) if years else 0,
                        "created_at": col.created_at,
                        "is_spine": col.is_spine,  # pinned first in its lens
                        # A collection's year span, shown after its title — for
                        # Movements/Auteurs only (a List spans everything, so it's
                        # meaningless there).
                        "span": (
                            ""
                            if not years or lens.slug == "lists"
                            else (
                                str(min(years))
                                if min(years) == max(years)
                                else f"{min(years)}–{max(years)}"
                            )
                        ),
                    }
                )
            # Collapsed-bar completion meter: how much of the lens the user has seen.
            n_films = len(lens_film_ids)
            n_seen = len(lens_film_ids & seen_ids)
            pct_num = round(100 * n_seen / n_films) if n_films else 0
            pct_label = f"{pct_num}%" if user.is_authenticated else "—"
            # Original muted warm grays for the chip; the left-edge spine matches it.
            header_gray = _LENS_HEADER_GRAYS.get(lens.slug, "#736e64")

            lens_blocks.append(
                {
                    "name": lens.name,
                    "slug": lens.slug,
                    "desc": lens.description.strip(),
                    "color": header_gray,
                    "title_color": _readable_text(header_gray),
                    "collections": cols,
                    "n_films": n_films,
                    "n_seen": n_seen,
                    "pct_num": pct_num,
                    "pct_label": pct_label,
                }
            )

        # One global collection filter/sort control (top-right of the page) drives
        # every lens at once. Its decade options are the union across the canon; it
        # only appears once there are enough collections to be worth filtering.
        all_cols = [c for lb in lens_blocks for c in lb["collections"]]
        canon_filter_decades = sorted({d for c in all_cols for d in c["decades"]})
        show_canon_filter = len(all_cols) >= 5
        # Search (collections + films) is available whenever there's a canon to
        # search; it works off the already-rendered DOM, so no extra payload.
        show_search = len(all_cols) >= 1

        # "Discover a random collection" slot machine: the pool is every NOT-yet-
        # completed collection, with the metadata the modal shows. The client picks
        # one weighted toward the ones the user has seen the fewest films in
        # (weight = 1/(seen+1)); never a completed collection.
        random_pool = [
            {
                "name": c["name"],
                "slug": c["slug"],
                "lens": c["lens_singular"],
                "span": (f"{c['min_year']}–{c['max_year']}" if c["min_year"] else "—"),
                "count": len(c["tiles"]),
                "seen": c["seen"],
                "desc": c["short_description"],
            }
            for c in all_cols
            if not c["completed"] and not c["is_spine"]
        ]
        show_random = len(random_pool) >= 2

        # ---- "All Films": a chronological timeline, bracketed by decade ----
        # (campaign-orphaned films are out of the canon — excluded everywhere)
        all_tiles = []
        for f in Film.objects.filter(orphaned_via_campaign=False):
            in_colls = film_collections.get(f.id, [])
            all_tiles.append(
                {
                    "film_id": f.id,
                    "title": f.title,
                    "seen": f.id in seen_ids,
                    "rating": seen_ratings.get(f.id, ""),
                    "collections_json": json.dumps(in_colls, ensure_ascii=False),
                    "collections_count": len(in_colls),
                    "alt": f.alternate_title or "",
                    "director": f.director or "",
                    "country": f.country or "",
                    "year": f.release_date.year,
                    "centrality": cent_map.get(f.id, 1),
                    "desc": f.overview,
                    "points": fmt_points(idx["value"].get(f.id, 0.0)),
                    "poster_url": f.poster_url,
                    "tmdb_url": f.tmdb_url,
                    "reviews_url": f.reviews_url,
                    "trailer_url": f.trailer_search_url,
                    "analysis_url": f.analysis_search_url,
                    "watch_url": f.watch_url,
                }
            )
        all_tiles.sort(key=lambda t: (t["year"], t["title"].lower()))
        film_decades = []
        for t in all_tiles:
            dec = (t["year"] // 10) * 10
            if not film_decades or film_decades[-1]["decade"] != dec:
                film_decades.append({"decade": dec, "films": []})
            film_decades[-1]["films"].append(t)
        all_films_count = len(all_tiles)
        # Per-decade "spark": one dot per release year (grouped), positioned along
        # a 10-year line. Purely decorative; shown only when a decade is collapsed.
        for d in film_decades:
            by_year = {}
            by_year_full = {}
            prev_year = None
            for t in d["films"]:
                t["show_year"] = (
                    t["year"] != prev_year
                )  # only the first film of a year shows it
                prev_year = t["year"]
                by_year.setdefault(t["year"], []).append(t["title"])
                by_year_full.setdefault(t["year"], []).append(t)
            # films grouped by year → one connected row of tiles per year
            d["years"] = [
                {"year": y, "films": fs} for y, fs in sorted(by_year_full.items())
            ]
            # aggregate points across every film in the decade
            d["points_total"] = fmt_points(
                sum(float(str(t["points"]).replace(",", "")) for t in d["films"])
            )
            d["spark"] = [
                {
                    "year": y,
                    "pct": round(((y - d["decade"]) + 0.5) * 10, 2),
                    "films": ts,
                    # dot diameter grows with the year's film count (capped)
                    "sz": min(4 + (len(ts) - 1), 9),
                }
                for y, ts in sorted(by_year.items())
            ]
        # Distinct directors (split co-directed credits) for the timeline filter.
        dir_set = set()
        for t in all_tiles:
            for nm in (t["director"] or "").split(","):
                if nm.strip():
                    dir_set.add(nm.strip())
        directors = sorted(dir_set, key=str.lower)

        ctx.update(
            {
                "lens_count": Lens.objects.exclude(
                    slug__in=_RETIRED_LENS_SLUGS
                ).count(),
                "film_decades": film_decades,
                "all_films_count": all_films_count,
                "all_directors": directors,
                "collection_count": Collection.objects.count(),
                "film_count": film_count,
                "max_points": fmt_points(max_score),
                "collections_completed": collections_completed,
                "lens_blocks": lens_blocks,
                "show_canon_filter": show_canon_filter,
                "canon_filter_decades": canon_filter_decades,
                "show_search": show_search,
                "show_random": show_random,
                "random_pool": random_pool,
                "seen_count": seen_count,
                "not_yet_seen": film_count - seen_count,
                "points_to_earn": fmt_points(max_score - seen_score),
                "goal_progress": goal_progress,
                "goal_columns": goal_columns,
                "goals_desc": goals_desc,
                "goals_full": goals_full,
                "rating_count": rating_count,
                "rating_avg": rating_avg,
                "goal_recs": goal_recs,
                "goal_slots": held,
                "goal_max": MAX_GOALS,
            }
        )
        # Guest mode: logged-out visitors get the compact scoring payload so their
        # browser can compute a live Cinephilia Score as they rate films locally.
        if not user.is_authenticated:
            from scoring.scoring import guest_scoring_payload

            ctx["guest_canon"] = guest_scoring_payload()
            # Context for the learn-more toast's pitch modal (shown to anon).
            ctx.update(pitch_modal_context())
        else:
            # "Recommend a goal" modal state (members only).
            from ops.models import Setting

            try:
                per_day = int(Setting.get("ai_uses_per_day", "1") or 1)
            except (TypeError, ValueError):
                per_day = 1
            ctx["ai_next_available"] = user.ai_next_available_at()
            ctx["ai_uses_per_day"] = max(1, per_day)
            ctx["films_rated_count"] = UserFilm.objects.filter(user=user).count()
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
        slot = goal.slot  # report the freed slot so the client empties it
        goal.delete()
        in_goals = False
    else:
        # Fill the lowest free slot (1..MAX_GOALS). None free → at the cap.
        used = set(
            Goal.objects.filter(user=request.user).values_list("slot", flat=True)
        )
        slot = next((s for s in range(1, MAX_GOALS + 1) if s not in used), None)
        if slot is None:
            return JsonResponse(
                {"ok": False, "error": "limit", "max": MAX_GOALS}, status=409
            )
        Goal.objects.create(user=request.user, collection=col, slot=slot)
        in_goals = True
    return JsonResponse(
        {
            "ok": True,
            "in_goals": in_goals,
            "slot": slot,
            "goal_count": Goal.objects.filter(user=request.user).count(),
            "max": MAX_GOALS,
            "goal_progress": goal_progress(request.user),
        }
    )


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
    created = UserFilm.objects.filter(user=request.user, film=film).first() is None
    # Route through the scoring service: writes UserFilm + ledger event(s) +
    # updates the score cache in one transaction.
    from scoring.mutations import log_film as _log_film

    _log_film(request.user, film, rating)
    # Fire the user's outbound webhooks only on a genuinely NEW log (not a re-rate),
    # off the request thread — best-effort, never blocks or breaks the response.
    if created:
        from webhooks.delivery import fire_film_logged

        fire_film_logged(request.user, film, rating)
    agg = UserFilm.objects.filter(user=request.user).aggregate(
        n=Count("id"),
        a=Avg("rating"),
    )
    resp = {
        "ok": True,
        "created": created,
        "rating": str(rating),
        "title": film.title,
        "log_count": agg["n"],
        "log_avg": round(float(agg["a"]), 2) if agg["a"] is not None else None,
    }
    resp.update(user_numbers(request.user))  # score, pct, seen/not-seen, etc.
    return JsonResponse(resp)


@login_required
@require_POST
def unlog_film(request, film_id):
    """Remove the user's log (the ``UserFilm`` seen record + rating) for a Film.
    Idempotent — a no-op if it wasn't logged. AJAX endpoint driven by the film
    modal's "Unlog" action; returns the recomputed figures so the page updates."""
    film = get_object_or_404(Film, pk=film_id)
    from scoring.mutations import unlog_film as _unlog_film

    _unlog_film(request.user, film)
    resp = {"ok": True, "title": film.title}
    resp.update(user_numbers(request.user))
    return JsonResponse(resp)


def apply_guest_import(user, *, films, goals, paired, answers):
    """Idempotently import a guest's locally-saved ratings + goals (and, for a
    taste-pairing sign-up, their three taste answers) into ``user``'s account.

    The single source of truth for the guest→account save, shared by the
    client-side flush (``guest_import``) and the passwordless magic-link verify.
    Safe + additive: films already logged and goals already set are left
    untouched (existing DB value wins), goals honor the ``MAX_GOALS`` cap, and
    unknown/invalid ids are ignored — so it can run more than once (e.g. the
    magic-link server import plus the same-browser client flush) with no harm.
    Onboarding state is deliberately NOT touched: a fresh account already starts
    at 2 (the welcome toast) and an import must never regress a returning user
    off state 3. Returns ``(imported_films, imported_goals)``."""
    films = films if isinstance(films, dict) else {}
    goals = goals if isinstance(goals, list) else []
    answers = answers if isinstance(answers, dict) else {}

    from scoring.mutations import log_film as _log_film

    def _int(x):
        try:
            return int(x)
        except (TypeError, ValueError):
            return None

    seen = set(UserFilm.objects.filter(user=user).values_list("film_id", flat=True))
    valid_films = set(
        Film.objects.filter(
            id__in=[i for i in (_int(k) for k in films) if i is not None]
        ).values_list("id", flat=True)
    )
    imported_films = 0
    for k, rating in films.items():
        fid = _int(k)
        if fid is None or fid in seen or fid not in valid_films:
            continue
        try:
            r = Decimal(str(rating)).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            continue
        r = min(max(r, RATING_MIN), RATING_MAX)
        _log_film(user, Film.objects.get(id=fid), r)
        seen.add(fid)
        imported_films += 1

    have_goals = set(
        Goal.objects.filter(user=user).values_list("collection_id", flat=True)
    )
    used_slots = set(Goal.objects.filter(user=user).values_list("slot", flat=True))
    valid_colls = set(
        Collection.objects.filter(
            id__in=[i for i in (_int(g) for g in goals) if i is not None]
        ).values_list("id", flat=True)
    )
    imported_goals = 0
    for g in goals:
        cid = _int(g)
        if cid is None or cid in have_goals or cid not in valid_colls:
            continue
        slot = next((s for s in range(1, MAX_GOALS + 1) if s not in used_slots), None)
        if slot is None:
            break  # at the cap
        Goal.objects.create(user=user, collection_id=cid, slot=slot)
        have_goals.add(cid)
        used_slots.add(slot)
        imported_goals += 1

    # A pairing sign-up carries the three taste answers + counts as one AI use —
    # persist them so the member can review/edit on /settings and the quota starts.
    if paired:
        from django.utils import timezone as _tz

        fc = answers.get("focus")
        user.taste_foreign = str(answers.get("foreign", ""))[:20]
        user.taste_oldest_decade = str(answers.get("oldest_decade", ""))[:12]
        user.taste_collection_types = (
            [str(x)[:60] for x in fc][:10] if isinstance(fc, list) else []
        )
        user.last_ai_use_at = _tz.now()
        user.save(
            update_fields=[
                "taste_foreign",
                "taste_oldest_decade",
                "taste_collection_types",
                "last_ai_use_at",
            ]
        )

    return imported_films, imported_goals


@login_required
@require_POST
def guest_import(request):
    """Flush a guest's browser-saved (guest-mode) ratings + goals into their
    account on first sign-in. Idempotent + safe (see ``apply_guest_import``).
    Body is JSON: ``{"films": {film_id: rating}, "goals": [collection_id, ...],
    "paired": bool, "answers": {...}}``."""
    import json

    try:
        data = json.loads(request.body.decode() or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False}, status=400)
    films = data.get("films") if isinstance(data.get("films"), dict) else {}
    goals = data.get("goals") if isinstance(data.get("goals"), list) else []
    paired = bool(data.get("paired"))
    answers = data.get("answers") if isinstance(data.get("answers"), dict) else {}
    user = request.user

    imported_films, imported_goals = apply_guest_import(
        user, films=films, goals=goals, paired=paired, answers=answers
    )

    # The page was server-rendered BEFORE this flush ran, so its top-bar score
    # still shows the pre-import (zero) value. Return the fresh score/% so the
    # client can roll the nav band to the real number without a reload.
    from scoring.scoring import user_score as _user_score

    score, pct = _user_score(user)
    return JsonResponse(
        {
            "ok": True,
            "films": imported_films,
            "goals": imported_goals,
            "score": fmt_points(score),
            "pct": f"{pct}%",
        }
    )


# --- Logger (/logger/) — fast drag-to-rate onboarding ----------------------


def _logger_collections(film_ids):
    """(names, ids) for the given films — the real memberships. ``names`` is
    ``{film_id: ["Name (LensSingular)", ...]}`` for the Logger info panel; ``ids``
    is ``{film_id: [collection_id, ...]}`` so the client can deplete the right
    collections as films are logged/dismissed (the "exhausted" dropdown state)."""
    names, ids = defaultdict(list), defaultdict(list)
    for cf in CollectionFilm.objects.filter(film_id__in=list(film_ids)).select_related(
        "collection", "collection__lens"
    ):
        lens = cf.collection.lens.name
        sing = lens[:-1] if lens.endswith("s") else lens
        names[cf.film_id].append(f"{cf.collection.name} ({sing})")
        ids[cf.film_id].append(cf.collection_id)
    return names, ids


def _modal_payload(f, idx, coll_map, rating="", seen=False, coll_ids=None):
    """Full per-film dict — everything the drag info panel AND the shared film
    modal need (so a logged film can open the standard modal). ``coll_ids`` (when
    given) adds the film's collection PKs, letting the Logger deplete collections
    toward the "exhausted" dropdown state."""
    names = coll_map.get(f.id, [])
    return {
        "film_id": f.id,
        "poster_url": f.poster_url,
        "title": f.title,
        "alt": f.alternate_title or "",
        "director": f.director or "",
        "country": f.country or "",
        "year": f.release_date.year if f.release_date else "",
        "points": fmt_points(idx["value"].get(f.id, 0.0)),
        "desc": (f.overview or "").strip(),
        "tmdb_url": f.tmdb_url,
        "reviews_url": f.reviews_url,
        "trailer_url": f.trailer_search_url,
        "analysis_url": f.analysis_search_url,
        "watch_url": f.watch_url,
        "collections": names,
        "collections_json": json.dumps(names, ensure_ascii=False),
        "collection_ids": (coll_ids or {}).get(f.id, []),
        "rating": str(rating) if rating != "" else "",
        "seen": seen,
    }


def _logger_payload(films, idx, coll_map, coll_ids=None):
    """The per-film dicts for the pool (Section 1) — unseen films."""
    return [_modal_payload(f, idx, coll_map, coll_ids=coll_ids) for f in films]


def _pick_unseen(user, n, collection_id=None, exclude_ids=()):
    """n random films (with a poster) the user has NOT logged as seen. Only films
    that are a member of at least one Collection — films with no membership
    aren't part of the canon, so they never appear here. Optionally restricted
    to one Collection; excludes ids already in play."""
    members = CollectionFilm.objects.all()
    if collection_id:
        members = members.filter(collection_id=collection_id)
    member_ids = members.values_list("film_id", flat=True)

    qs = (
        Film.objects.filter(id__in=member_ids)
        .exclude(poster_path__isnull=True)
        .exclude(poster_path="")
    )
    # A guest (AnonymousUser) has no seen records — everything is "unseen".
    if user.is_authenticated:
        qs = qs.exclude(seen_by__user=user)
    # "Haven't seen" skips are client-side only (in-memory, reset on refresh); the
    # Logger passes them here as exclude_ids. Nothing is persisted per-user.
    if exclude_ids:
        qs = qs.exclude(id__in=list(exclude_ids))
    return list(qs.order_by("?")[:n])


@method_decorator(ensure_csrf_cookie, name="dispatch")
class LoggerView(TemplateView):
    """The PUBLIC front door (also at ``/``): a taste-pairing onboarding. A guest
    rates a 10-film grid (kept in the browser via guest mode), answers three quick
    questions, and an LLM pairs them with the canon Collections that fit — saved to
    their account on sign-in. Uses the same rating machinery as before."""

    template_name = "logger.html"
    POOL = 10  # a 10-film grid drives the "rate 10 → get paired" onboarding
    # The dropdown always pre-selects a focused, recognizable list (the 21st-century
    # greats); the visitor can switch to any Collection or "All films".
    FIRST_DEFAULT_COLLECTION = "Greatest Films of the 21st Century"

    def get(self, request, *args, **kwargs):
        # The homepage ("/") is the guest front door. A logged-in visitor hitting the
        # root lands on /canon instead — only anonymous visitors get the Logger there.
        # (Explicit /logger/ still serves the Logger to everyone.)
        if request.user.is_authenticated and request.path == "/":
            return redirect("canon")
        return super().get(request, *args, **kwargs)

    def _first_default_collection(self):
        """Always pre-select the 21st-century list (the dropdown lets you change it)."""
        return (
            Collection.objects.filter(
                name__iexact=self.FIRST_DEFAULT_COLLECTION
            ).first()
            or Collection.objects.filter(name__icontains="21st Century").first()
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        idx = catalog_index()
        default_coll = self._first_default_collection()
        default_filter_id = default_coll.id if default_coll else None
        films = _pick_unseen(user, self.POOL, default_filter_id)
        coll_map, coll_ids = _logger_collections([f.id for f in films])
        pool = _logger_payload(films, idx, coll_map, coll_ids)
        ctx["pool_films"] = pool
        ctx["pool_json"] = mark_safe(json.dumps(pool, ensure_ascii=False))
        ctx["pool_size"] = self.POOL
        # collections grouped by Lens for the custom "Show films from" dropdown,
        # ordered Lists → Movements → Auteurs (the canonical lens order).
        colls = sorted(
            Collection.objects.select_related("lens").all(),
            key=_logger_filter_key,
        )
        lens_groups = []
        for lens_name, items in groupby(colls, key=lambda c: c.lens.name):
            lens_groups.append(
                {
                    "lens": lens_name,
                    "items": [
                        {"id": c.id, "name": c.name, "spine": c.is_spine} for c in items
                    ],
                }
            )
        ctx["filter_lens_groups"] = lens_groups
        # which dropdown option starts selected (first-visit default vs. All films)
        ctx["default_filter_id"] = default_filter_id or ""
        ctx["default_filter_name"] = default_coll.name if default_coll else "All films"
        # every film the user has logged, most-recently-logged first (full modal
        # payload). A guest has none server-side (their ratings live in the browser).
        logged = (
            list(
                UserFilm.objects.filter(user=user)
                .select_related("film")
                .order_by("-created_at")
            )
            if user.is_authenticated
            else []
        )
        seen_ids = {uf.film_id for uf in logged}
        lcoll, lcoll_ids = _logger_collections([uf.film_id for uf in logged])
        ctx["logged_films"] = [
            _modal_payload(
                uf.film, idx, lcoll, rating=uf.rating, seen=True, coll_ids=lcoll_ids
            )
            for uf in logged
        ]
        # Per-collection count of films this user hasn't yet seen — the starting
        # point for the dropdown's "exhausted" state. The client decrements a
        # collection as its films are logged or dismissed this session; at 0 the
        # option is crossed out and disabled. Cheap: one pass over all memberships.
        remaining = defaultdict(int)
        for cid, fid in CollectionFilm.objects.values_list("collection_id", "film_id"):
            if fid not in seen_ids:
                remaining[cid] += 1
        # every collection in the dropdown gets an entry (0 if fully seen)
        ctx["collection_remaining"] = {c.id: remaining.get(c.id, 0) for c in colls}
        # the film modal's rating slider needs the user's overall average
        agg = (
            UserFilm.objects.filter(user=user).aggregate(n=Count("id"), a=Avg("rating"))
            if user.is_authenticated
            else {"n": 0, "a": None}
        )
        ctx["rating_count"] = agg["n"]
        ctx["rating_avg"] = round(float(agg["a"]), 2) if agg["a"] is not None else None
        # Guest mode: the scoring payload so a logged-out visitor's browser can
        # compute a live Cinephilia Score as they rate the pooled films.
        if not user.is_authenticated:
            from scoring.scoring import guest_scoring_payload

            ctx["guest_canon"] = guest_scoring_payload()
        # "Oldest decade you're up for" slider (see catalog.taste.decade_labels).
        from catalog.taste import decade_labels

        labels, default_idx = decade_labels()
        ctx["decade_labels"] = labels
        ctx["decade_default_idx"] = default_idx
        ctx["decade_default_label"] = labels[default_idx] if labels else "1930s"
        ctx["decade_max_idx"] = max(len(labels) - 1, 0)
        return ctx


def logger_films(request):
    """JSON: a fresh batch of random unseen films (poster + info). Used to refill
    the pool after a rating and to repopulate it when the filter changes. Public
    so guests can replenish the Logger pool as they rate (auth-safe via
    ``_pick_unseen``)."""
    try:
        # Cap matches the largest "# of films" option on the Logger (100).
        n = max(1, min(int(request.GET.get("n", 1)), 100))
    except (TypeError, ValueError):
        n = 1
    coll = request.GET.get("collection") or ""
    collection_id = int(coll) if coll.isdigit() else None
    exclude = [int(x) for x in request.GET.getlist("exclude") if x.isdigit()]
    idx = catalog_index()
    films = _pick_unseen(request.user, n, collection_id, exclude)
    coll_map, coll_ids = _logger_collections([f.id for f in films])
    return JsonResponse({"films": _logger_payload(films, idx, coll_map, coll_ids)})


# --- Taste → Collection pairing endpoint (the /logger front door) ---------------
# Server-side backstop against LLM-cost abuse (the client also gates re-runs to
# +5 new ratings). Max pairing calls per session per rolling window.
_PAIR_MAX_PER_WINDOW = 6
_PAIR_WINDOW_SECS = 3600


@require_POST
def logger_pair(request):
    """Public endpoint: given a guest's ``{ratings, answers}``, run the one-shot
    LLM pairing and return the picked Collections + reasons. Never 500s — a
    misconfig / provider error degrades to a JSON error the client can show."""
    import time

    from django.conf import settings

    from ai.pairing import PairingError, pair_collections_rich

    try:
        data = json.loads(request.body.decode() or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "bad_request"}, status=400)
    ratings = data.get("ratings") if isinstance(data.get("ratings"), dict) else {}
    answers = data.get("answers") if isinstance(data.get("answers"), dict) else {}
    if len(ratings) < 10:
        return JsonResponse({"ok": False, "error": "need_more", "min": 10}, status=400)
    # bound the prompt size regardless of how many they've rated
    if len(ratings) > 60:
        ratings = dict(list(ratings.items())[:60])

    # DEV MOCK: skip the (billable) LLM call entirely and return canned picks built
    # from real collections — lets the modal UI be tuned for free. Gated on DEBUG so
    # it can never fire in production (see settings.PAIRING_MOCK / CB_PAIR_MOCK).
    if getattr(settings, "PAIRING_MOCK", False):
        result = _mock_pairing_result(ratings)
    else:
        now = time.time()
        hist = [
            t
            for t in request.session.get("pair_calls", [])
            if now - t < _PAIR_WINDOW_SECS
        ]
        if len(hist) >= _PAIR_MAX_PER_WINDOW:
            return JsonResponse({"ok": False, "error": "throttled"}, status=429)
        hist.append(now)
        request.session["pair_calls"] = hist  # count the attempt (bounds LLM spend)
        try:
            # Six picks: the modal shows three and keeps the rest as swap candidates
            # so "not for me" needs no extra LLM call. Also carries the taste read.
            result = pair_collections_rich(ratings, answers, limit=6)
        except PairingError:
            return JsonResponse({"ok": False, "error": "pairing_failed"}, status=503)
    picks = result.get("picks") or []
    # a guest's "seen" set = the films they rated (localStorage, not the DB); attach
    # each pick's films as full /canon mosaic tiles so the chips open the film modal.
    rated = {int(k): v for k, v in ratings.items() if str(k).isdigit()}
    _attach_pairing_film_chips(picks, rated)
    # ship the whole canon (id · name · lens) so the picker can swap in ANY
    # collection, not just the AI's reserves (the broad best-of Lists stay out).
    from ai.pairing import _EXCLUDED_REC_SLUGS

    catalog = [
        {"id": c.id, "name": c.name, "lens": c.lens.name, "slug": c.slug}
        for c in Collection.objects.select_related("lens").order_by(
            "lens__name", "name"
        )
        if c.slug not in _EXCLUDED_REC_SLUGS
    ]
    from scoring.scoring import catalog_index

    canon_count = len(catalog_index()["film_ids"])
    return JsonResponse(
        {
            "ok": True,
            "headline": result.get("headline"),
            "summary": result.get("summary"),
            "picks": picks,
            "catalog": catalog,
            "canon_count": canon_count,
        }
    )


@require_POST
def logger_collection_card(request):
    """One collection as a pairing-card payload (films + worth) so the /logger
    picker can swap in ANY collection the user chooses. No LLM — a manual pick,
    so there's no taste-match/reason; the client renders it as 'your pick' and
    uses the collection's own blurb. Public, cheap (a DB read), never 500s."""
    import json

    from django.utils.html import escape

    from scoring.scoring import catalog_index, fmt_points, points_to_finish

    try:
        data = json.loads(request.body.decode() or "{}")
        cid = int(data.get("collection_id"))
    except (ValueError, TypeError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "bad_request"}, status=400)
    col = Collection.objects.filter(id=cid).select_related("lens").first()
    if not col:
        return JsonResponse({"ok": False, "error": "not_found"}, status=404)
    ratings = data.get("ratings") if isinstance(data.get("ratings"), dict) else {}
    rated = {int(k): v for k, v in ratings.items() if str(k).isdigit()}
    tiles = _collection_tiles(col, None, ratings_override=rated)
    blurb = (col.short_description or (col.description or "").strip().split("\n")[0])[
        :200
    ]
    idx = catalog_index()
    return JsonResponse(
        {
            "ok": True,
            "pick": {
                "id": col.id,
                "name": col.name,
                "slug": col.slug,
                "lens": col.lens.name,
                "reason": escape(blurb),  # plain blurb → safe as innerHTML client-side
                "match": None,  # manual pick, no taste score
                "films": len(tiles),
                "points": fmt_points(points_to_finish(idx, cid, set(rated))),
                "film_chips": tiles,
                "seen_count": sum(1 for t in tiles if t.get("seen")),
            },
        }
    )


def _mock_pairing_result(ratings):
    """DEV-only canned pairing (NO LLM call). Builds six picks from real collections
    with fabricated match %/reasons + a taste read, so the /logger modal can be
    styled/tested for free. Only reached when settings.PAIRING_MOCK is on (DEBUG)."""
    from django.utils.html import escape

    from ai.pairing import _EXCLUDED_REC_SLUGS
    from scoring.scoring import catalog_index, fmt_points, points_to_finish

    idx = catalog_index()
    seen = {int(k) for k in ratings if str(k).isdigit()}
    cols = [
        c
        for c in Collection.objects.select_related("lens").order_by("id")
        if c.slug not in _EXCLUDED_REC_SLUGS
    ][:6]
    picks = [
        {
            "id": c.id,
            "name": c.name,
            "slug": c.slug,
            "lens": c.lens.name,
            "reason": f"Your ratings point straight here — you'll love <b>{escape(c.name)}</b>.",
            "match": max(70, 96 - i * 4),
            "points": fmt_points(points_to_finish(idx, c.id, seen)),
        }
        for i, c in enumerate(cols)
    ]
    return {
        "headline": "You like *bold, dreamlike* films.",
        "summary": "Mock analysis — visually daring, emotionally charged cinema like "
        "**Persona** that trusts mood over plot; tidy resolution leaves you cold.",
        "picks": picks,
    }


def _attach_pairing_film_chips(picks, rated):
    """Decorate each pick with ``film_chips`` — the full /canon mosaic tile payload
    (so a chip opens the shared film modal and can be logged) — plus ``seen_count``.
    ``rated`` is the guest's ``{film_id: rating}`` (localStorage, not the DB); it marks
    which films read as 'seen'."""
    ids = [p.get("id") for p in picks if p.get("id")]
    cols = {
        c.id: c for c in Collection.objects.filter(id__in=ids).select_related("lens")
    }
    for p in picks:
        col = cols.get(p.get("id"))
        tiles = _collection_tiles(col, None, ratings_override=rated) if col else []
        p["film_chips"] = tiles
        p["seen_count"] = sum(1 for t in tiles if t.get("seen"))


def _collection_tiles(collection, user, ratings_override=None):
    """The /canon mosaic tile dicts for one collection's films (tiny poster + full
    film-modal payload), chronological — same shape DiscoverView builds for c.tiles.
    ``ratings_override`` ({film_id: rating}) supplies the seen set directly (used by
    the /logger pairing flow, where 'seen' = the guest's localStorage ratings, not
    the DB); otherwise seen comes from the signed-in user's UserFilm rows."""
    from scoring.scoring import catalog_index

    idx = catalog_index()
    cent_map = idx["centrality"]
    value = idx["value"]
    if ratings_override is not None:
        seen_ratings = ratings_override
    elif getattr(user, "is_authenticated", False):
        seen_ratings = dict(
            UserFilm.objects.filter(user=user).values_list("film_id", "rating")
        )
    else:
        seen_ratings = {}
    seen_ids = set(seen_ratings)

    mems = list(
        collection.memberships.select_related("film").order_by(
            "film__release_date", "film__title"
        )
    )
    film_collections = defaultdict(list)
    for cf in CollectionFilm.objects.filter(
        film_id__in=[m.film_id for m in mems]
    ).select_related("collection", "collection__lens"):
        ln = cf.collection.lens.name
        lens_sing = ln[:-1] if ln.endswith("s") else ln
        film_collections[cf.film_id].append(
            {"name": f"{cf.collection.name} ({lens_sing})", "slug": cf.collection.slug}
        )

    tiles = []
    for m in mems:
        f = m.film
        tiles.append(
            {
                "film_id": f.id,
                "title": f.title,
                "seen": f.id in seen_ids,
                "rating": str(seen_ratings.get(f.id, "")),
                "collections_json": json.dumps(
                    film_collections.get(f.id, []), ensure_ascii=False
                ),
                "poster": f"https://image.tmdb.org/t/p/w92{f.poster_path}"
                if f.poster_path
                else "",
                "alt": f.alternate_title or "",
                "director": f.director or "",
                "country": f.country or "",
                "year": f.release_date.year if f.release_date else "",
                "centrality": cent_map.get(f.id, 1),
                "desc": (m.justification or "").strip() or f.overview,
                "points": fmt_points(value.get(f.id, 0.0)),
                "poster_url": f.poster_url,
                "tmdb_url": f.tmdb_url,
                "reviews_url": f.reviews_url,
                "trailer_url": f.trailer_search_url,
                "analysis_url": f.analysis_search_url,
                "watch_url": f.watch_url,
            }
        )
    return tiles


@login_required
@require_POST
def recommend_goal(request):
    """Member-only: spend one AI use to recommend + SET one fresh Collection goal
    (from their logged ratings + saved taste answers). Rate-limited by the user's
    AI quota; never 500s — misconfig/provider errors degrade to a JSON error."""
    from django.db import transaction
    from django.utils import timezone

    from ai.pairing import PairingError, recommend_goal_for_user

    user = request.user
    nxt = user.ai_next_available_at()
    if nxt is not None:
        return JsonResponse(
            {"ok": False, "error": "rate_limited", "next": nxt.isoformat()}, status=429
        )
    # a free goal slot must exist
    used_slots = set(Goal.objects.filter(user=user).values_list("slot", flat=True))
    slot = next((s for s in range(1, MAX_GOALS + 1) if s not in used_slots), None)
    if slot is None:
        return JsonResponse({"ok": False, "error": "no_slots"}, status=400)

    try:
        pick = recommend_goal_for_user(user)
    except PairingError as exc:
        return JsonResponse(
            {"ok": False, "error": "failed", "detail": str(exc)}, status=503
        )
    if not pick:
        return JsonResponse({"ok": False, "error": "failed"}, status=503)

    # set the goal + spend the AI use atomically (guard against a duplicate goal)
    with transaction.atomic():
        _, created = Goal.objects.get_or_create(
            user=user, collection_id=pick["id"], defaults={"slot": slot}
        )
        user.last_ai_use_at = timezone.now()
        user.save(update_fields=["last_ai_use_at"])
    # attach the collection's film tiles (posters) for the result modal
    from catalog.models import Collection

    coll = Collection.objects.select_related("lens").filter(id=pick["id"]).first()
    if coll:
        pick["tiles"] = _collection_tiles(coll, user)
    return JsonResponse({"ok": True, "pick": pick, "created": created, "next": None})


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
            col.memberships.select_related("film").order_by(
                "film__release_date", "film__title"
            )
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
            .annotate(k=Count("memberships"))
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
        # would gain by finishing the Collection — the value of the films they
        # haven't seen plus the completion bonus they'd unlock (see scoring).
        seen_count = sum(1 for f in films if f["seen"])
        points_to_gain = points_to_finish(catalog_index(), col.pk, seen_ids)

        # Masthead facts + filter option lists, all derived.
        years = [m.film.release_date.year for m in memberships]
        directors, countries = set(), set()
        for m in memberships:
            directors.update(
                d.strip() for d in (m.film.director or "").split(",") if d.strip()
            )
            countries.update(
                c.strip() for c in (m.film.country or "").split(",") if c.strip()
            )
        decades = [
            {"value": d, "label": f"{d}s"}
            for d in sorted({(y // 10) * 10 for y in years})
        ]

        ctx.update(
            {
                "collection": col,
                # Singular label for the Lens ("Lists" → "List", "Auteurs" → "Auteur").
                "lens_singular": col.lens.name[:-1]
                if col.lens.name.endswith("s")
                else col.lens.name,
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
                "points_to_gain": fmt_points(points_to_gain),
            }
        )
        return ctx
