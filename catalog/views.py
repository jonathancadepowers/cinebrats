import json
import random
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import groupby
from urllib.parse import quote, quote_plus

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db.models import Avg, Count, F
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.safestring import mark_safe
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from django.views.generic import TemplateView

from accounts import avatars
from accounts.bands import RATING_BANDS
from accounts.models import (
    LETTERBOXD_USERNAME_RE,
    MIN_BIRTH_YEAR,
    RATING_MAX,
    RATING_MIN,
    TWITTER_HANDLE_RE,
    Goal,
    TasteAnswer,
    TasteQuestion,
    UserFilm,
)
from accounts.templatetags.cb_text import commas
from accounts.views import (
    MIN_AGE,
    TASTE_ROW,
    TOP_TEN,
    _normalize_letterboxd,
    _normalize_twitter,
    film_modal_payload_for,
)
from scoring.scoring import (
    catalog_index,
    collection_worth,
    fmt_points,
    get_canon_index,
    goal_progress,
    points_to_finish,
    user_numbers,
)

from .canon_search import search as search_held
from .models import (
    FEATURE_MINUTES,
    Collection,
    CollectionFilm,
    Film,
    HeroImage,
    Lens,
    WatchGuide,
)
from .sorting import film_sort_key
from .tmdb import (
    TMDBError,
    discover_recent,
    get_movie,
    movie_directors,
    search_movie,
    sync_film,
)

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


def _safe_welcome_next(request, default):
    """A same-host relative path from ?next=, or ``default`` — never an open
    redirect. Mirrors ``accounts.magiclink._safe_next``'s rule."""
    candidate = request.GET.get("next", "")
    if (
        candidate
        and candidate.startswith("/")
        and not candidate.startswith("//")
        and url_has_allowed_host_and_scheme(
            candidate,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
    ):
        return candidate
    return default


class HomeView(TemplateView):
    """Public marketing landing. Signed-in members are sent to their own page."""

    template_name = "home.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect("my_profile")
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
        # A returning member who was headed somewhere specific (e.g. the
        # Recommend tool's "rate 10 films" CTA) before ReturningMemberMiddleware
        # bounced them here carries that destination as ?next= — sign back in
        # from this page and land there instead of the generic profile default.
        ctx["next_url"] = _safe_welcome_next(self.request, "/canon/")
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


def collection_films_context(collection, user, *, show_viewer_data=None):
    """The metrics-bar + per-film-row context for a collection page. Shared by
    ``CollectionDetailView`` and the ``collection_films`` live-refresh endpoint,
    so the film section can be re-rendered on its own after a campaign enacts
    (adding/removing a film) without a page reload.

    ``show_viewer_data`` decides whether the viewer's own columns render (their
    rating, the seen ticks, "My % Complete"). It defaults to "whenever someone
    is signed in", which is what the Canon drill-in wants. The public collection
    page passes ``False``: it is about the collection and nobody else, so it
    reads identically whether or not you happen to be logged in.
    """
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

    # Per-film rows: the shared modal payload (so the title opens the standard
    # modal) plus community reach/rating and the viewer's own seen/rating.
    if show_viewer_data is None:
        show_viewer_data = user.is_authenticated
    my = {}
    if show_viewer_data and user.is_authenticated:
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
        # The film's own public page, which the public collection page links to.
        row["page_url"] = reverse("watch_guide_page", args=[f.tmdb_id])
        row["collection_count"] = len(coll_names[f.id])
        rows.append(row)

    # Full editorial description (minus the Sources section) shown above the
    # films — first paragraph by default, the rest behind a toggle. desc_has_more
    # (>1 paragraph) decides whether the toggle button renders.
    desc_body = _description_body(collection.description)
    desc_has_more = len([p for p in desc_body.split("\n\n") if p.strip()]) > 1
    is_list = collection.lens.slug == "lists"
    return {
        "collection": collection,
        "show_viewer_data": show_viewer_data,
        "desc_body": desc_body,
        "desc_has_more": desc_has_more,
        # A List's Sources box always sits behind the same "Show more" fold as
        # the rest of the description — so the toggle must render even when
        # the description text alone is short enough not to need one.
        "desc_toggle_needed": desc_has_more or bool(is_list and collection.sources),
        "meta": {
            "films_count": len(films),
            "span": span,
            "directors": len(directors),
            "countries": len(countries),
            "sources": len(collection.sources or []),
            # The viewer's own progress through this collection. ``my`` holds a
            # row per film they've logged, so its overlap with the membership is
            # the seen count. Empty for an anonymous viewer.
            "seen_count": len(my),
            "pct_complete": round(100 * len(my) / len(films)) if films else 0,
        },
        "analysis_url": (
            "https://www.youtube.com/results?search_query="
            + quote_plus(f"{collection.name} cinema analysis")
        ),
        # The last metric differs by Lens: Movements/Auteurs get an ANALYSIS
        # link ("Learn More"); Lists get a SOURCES count.
        "is_list": is_list,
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


@require_GET
def collection_fragment(request, collection_slug):
    """The body of one Collection's drill-in panel, as a fragment.

    Two callers, two modes. The member's own Canon Progress drill-in
    (/canon/browse/) takes the default: their seen ticks, their ratings, their
    progress. The public canon at /canon/ passes ``?public=1``, which drops
    every trace of the viewer and omits the hero — the drill-in already shows
    the collection's name in its own compact header, and repeating a second
    big title inside the panel reads as two pages stacked.

    This IS the collection page now — there is no separate standalone
    /c/<slug>/ template. Both callers build context through the same
    ``collection_films_context`` helper, so the two drill-ins never drift.
    """
    collection = get_object_or_404(
        Collection.objects.select_related("lens"), slug=collection_slug
    )
    public = request.GET.get("public") == "1"
    ctx = {"collection": collection, "omit_hero": public}
    ctx.update(
        collection_films_context(
            collection,
            request.user,
            show_viewer_data=False if public else None,
        )
    )
    from campaigns.views import campaign_panel_context

    ctx.update(campaign_panel_context(collection, request.user))
    html = render_to_string(
        "partials/_collection_detail_body.html", ctx, request=request
    )
    return JsonResponse(
        {
            "ok": True,
            "html": html,
            "name": collection.name,
            "slug": collection.slug,
            "lens": collection.lens.singular,
        }
    )


# Words that belong to the surname they precede ("von Trier", "del Toro").
_SURNAME_PARTICLES = frozenset(
    {"von", "van", "der", "den", "de", "del", "della", "di", "da", "du", "la", "le"}
)


def _director_surnames(director):
    """The surname(s) of a film's director(s), for a figure that has room for
    one word: "Lana Wachowski, Lilly Wachowski" → "Wachowski", "Joel Coen,
    Ethan Coen" → "Coen", "Lars von Trier" → "von Trier". Two directors with
    different surnames are joined with an ampersand.

    It reads the LAST word as the surname, which is wrong for a name written
    family-name-first (Bong Joon Ho, Wong Kar-wai) — TMDB does not say which
    order a name is in.
    """
    names = []
    for person in (director or "").split(","):
        words = person.split()
        if not words:
            continue
        start = len(words) - 1
        while start > 0 and words[start - 1].lower() in _SURNAME_PARTICLES:
            start -= 1
        surname = " ".join(words[start:])
        if surname not in names:
            names.append(surname)
    return " & ".join(names)


def _watch_guide_collections(film):
    """The names of the collections ``film`` belongs to, in name order — what
    the metrics row's collections count lists when it is hovered."""
    return list(
        CollectionFilm.objects.filter(film=film)
        .order_by("collection__name")
        .values_list("collection__name", flat=True)
    )


def _watch_guide_metrics(film, idx, collection_names):
    """The Watch Guide's metrics row, as ``(label, value)`` pairs."""
    return [
        ("Release Year", film.release_date.year if film.release_date else "—"),
        ("Director", _director_surnames(film.director) or "—"),
        ("Collections", commas(len(collection_names))),
        ("Cinephilia Points", fmt_points(idx["value"].get(film.pk, 0))),
    ]


# The guide's sections, in reading order: what each is called, whether it is
# safe before watching, and the line saying what it is and when to read it.
_WATCH_GUIDE_SECTIONS = [
    {
        "key": "case",
        "title": "The Case",
        "spoilers": False,
        "sub": "Why this film earns your time. Read before you commit.",
    },
    {
        "key": "briefing",
        "title": "The Briefing",
        "spoilers": False,
        "sub": (
            "The cultural, political, and cinematic context this film assumes "
            "you have. Read right before you watch."
        ),
    },
    {
        "key": "debrief",
        "title": "The Debrief",
        "spoilers": True,
        "sub": (
            "Once you\u2019ve finished the film, watch and read what others made of it."
        ),
    },
]


def _watch_guide_debrief_links(film):
    """Where to read and watch other people on ``film``, once you have seen it.

    The Debrief carries no writing of its own: each entry is a search for this
    film on someone else's site (or, for Rotten Tomatoes, the film's own page
    when we hold its slug). ``key`` picks the site's mark in the template.
    """
    year = film.release_date.year if film.release_date else ""
    titled = f"{film.title} {year}".strip()
    return [
        {"key": "youtube", "name": "YouTube", "url": film.analysis_search_url},
        {"key": "rt", "name": "Rotten Tomatoes", "url": film.reviews_url},
        {
            "key": "substack",
            "name": "Substack",
            "url": f"https://substack.com/search/{quote(titled)}?searching=all_posts",
        },
        {
            "key": "reddit",
            "name": "Reddit",
            "url": "https://www.reddit.com/search/?q="
            + quote_plus(f"{titled} discussion"),
        },
        {
            "key": "criterion",
            "name": "Criterion",
            "url": f"https://www.criterion.com/search?q={quote_plus(film.title)}",
        },
    ]


def _watch_guide_sections(film):
    """The guide's sections for ``film``: The Case and The Briefing with the
    points stored for it (``catalog.WatchGuide`` — none until its guide has
    been written), the Debrief with its links out."""
    guide = WatchGuide.objects.filter(film=film).first()
    sections = [
        {
            **sec,
            "points": guide.points(sec["key"]) if guide else [],
            "links": [],
            "written": sec["key"] in ("case", "briefing"),
        }
        for sec in _WATCH_GUIDE_SECTIONS
    ]
    sections[-1]["links"] = _watch_guide_debrief_links(film)
    return sections


def _watch_guide_companion(film, user):
    """What the AI Watch Companion's button carries for ``film`` and this
    viewer: the prompt in its three parts, the assistants on offer, and the
    viewer's own choice and standing note (both blank until they set them)."""
    from accounts import companion

    return {
        **companion.prompt_parts(film),
        "tools": json.dumps(companion.TOOLS),
        "tool": getattr(user, "ai_companion_tool", "") or "",
        "custom_url": getattr(user, "ai_companion_custom_url", "") or "",
        "note": getattr(user, "ai_companion_note", "") or "",
        "open_in": getattr(user, "ai_companion_open_in", "") or "",
        "note_max": companion.NOTE_MAX,
    }


def _collection_seo(collection, ctx, request):
    """What a search engine reads about a collection's page: a title saying
    what it holds, the collection's own summary as the description, the page's
    address as the one to index, and its films as schema.org data (an
    ``ItemList`` of the film pages, and where the page sits under the canon).

    A List is titled by its own name, which already says it is a list of
    films. A Movement or an Auteur is a name alone, so its title adds how many
    essential films the page holds."""
    count = ctx["meta"]["films_count"]
    url = request.build_absolute_uri(reverse("collection_page", args=[collection.slug]))
    headline = collection.name
    if not ctx["is_list"]:
        headline += f": {commas(count)} Essential Film{'' if count == 1 else 's'}"
    summary = (collection.short_description or "").strip() or (
        f"The {commas(count)} essential film{'' if count == 1 else 's'} of "
        f"{collection.name}, each with a CineBrats Watch Guide."
    )
    listing = {
        _LD_TYPE: "ItemList",
        "name": collection.name,
        "description": summary,
        "url": url,
        "numberOfItems": count,
        "itemListElement": [
            {
                _LD_TYPE: "ListItem",
                "position": i,
                "name": row["title"],
                "url": request.build_absolute_uri(row["page_url"]),
            }
            for i, row in enumerate(ctx["film_rows"], start=1)
        ],
    }
    crumbs = {
        _LD_TYPE: "BreadcrumbList",
        "itemListElement": [
            {
                _LD_TYPE: "ListItem",
                "position": 1,
                "name": _CANON_NAME,
                "item": request.build_absolute_uri(reverse("canon")),
            },
            {_LD_TYPE: "ListItem", "position": 2, "name": collection.name, "item": url},
        ],
    }
    return {
        "page_title": f"{headline} · CineBrats",
        "share_title": headline,
        "meta_description": summary,
        "canonical_url": url,
        "jsonld": _ld_json({**_LD_CONTEXT, "@graph": [listing, crumbs]}),
    }


@require_GET
def collection_page(request, collection_slug):
    """``/c/<slug>/`` — a collection as a page of its own, open to anyone and
    written to be found by a search. The same body as the drill-ins, with no
    trace of the viewer; each film's title links on to that film's page.

    A signed-in member is taken to this collection in their OWN drill-in, so
    the signed-in experience stays the one they know. ``?public=1`` shows a
    member the page as a stranger gets it.
    """
    collection = get_object_or_404(
        Collection.objects.select_related("lens"), slug=collection_slug
    )
    user = request.user
    if user.is_authenticated and request.GET.get("public") != "1":
        return redirect(f"/{user.profile_slug}/#/c/{collection.slug}")
    ctx = {"collection": collection}
    ctx.update(collection_films_context(collection, user, show_viewer_data=False))
    ctx.update(_collection_seo(collection, ctx, request))
    return render(request, "collection_page.html", ctx)


def _canon_film_or_404(tmdb_id):
    """``(film, canon index)`` for a film that has a Watch Guide page at all —
    one in the canon. Any other film, held or not, is a 404."""
    film = get_object_or_404(Film, tmdb_id=tmdb_id)
    idx = get_canon_index()
    if film.pk not in idx["canon_film_ids"]:
        raise Http404("No watch guide for a film outside the canon.")
    return film, idx


def _watch_guide_body_context(film, idx):
    """What the Watch Guide's body needs whoever is reading it: the member's
    drill-in and the public page both start from this."""
    collection_names = _watch_guide_collections(film)
    return {
        "film": film,
        "metrics": _watch_guide_metrics(film, idx, collection_names),
        "collection_names": collection_names,
        "sections": _watch_guide_sections(film),
    }


@require_GET
def watch_guide_fragment(request, tmdb_id):
    """The body of one film's Watch Guide, as a fragment for the member page's
    Canon drill-in (``#/f/<tmdb_id>``). Canon films only — a film in no
    collection has no guide.
    """
    film, idx = _canon_film_or_404(tmdb_id)
    html = render_to_string(
        "partials/_watch_guide_body.html",
        {
            **_watch_guide_body_context(film, idx),
            "companion": _watch_guide_companion(film, request.user),
        },
        request=request,
    )
    return JsonResponse(
        {"ok": True, "html": html, "title": film.title, "tmdb_id": film.tmdb_id}
    )


# schema.org's key for what a thing is, and the canon's name as search engines
# are told it: both are written many times below, by the film page and /canon/.
_LD_TYPE = "@type"
_LD_CONTEXT = {"@context": "https://schema.org"}
_CANON_NAME = "The CineBrats Canon"


def _and_list(names):
    """``names`` as a phrase: "A", "A and B", "A, B and C"."""
    names = list(names)
    if len(names) < 3:
        return " and ".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _ld_json(data):
    """``data`` as JSON that is safe inside a ``<script>`` block: the three
    characters that could close the block or open a tag are written as
    escapes, which a JSON parser reads back unchanged."""
    return (
        json.dumps(data, ensure_ascii=False)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


def _watch_guide_seo(film, request):
    """What a search engine reads about a film's page: the title and
    description written for someone deciding whether to watch it, the page's
    own address as the one to index, and the film described as schema.org
    data (a ``Movie``, and where the page sits under the canon)."""
    year = film.release_date.year if film.release_date else None
    label = f"{film.title} ({year})" if year else film.title
    url = request.build_absolute_uri(reverse("watch_guide_page", args=[film.tmdb_id]))
    canon_url = request.build_absolute_uri(reverse("canon"))
    directors = [d.strip() for d in (film.director or "").split(",") if d.strip()]
    by = f", directed by {_and_list(directors)}" if directors else ""
    headline = f"{label}: Why Watch It and What to Know First"
    stills = film.backdrop_row
    image = stills[0] if stills else film.poster_url

    movie = {_LD_TYPE: "Movie", "name": film.title, "url": url}
    if film.release_date:
        movie["datePublished"] = film.release_date.isoformat()
    if directors:
        movie["director"] = [{_LD_TYPE: "Person", "name": d} for d in directors]
    if film.runtime:
        movie["duration"] = f"PT{film.runtime}M"
    if image:
        movie["image"] = image
    crumbs = {
        _LD_TYPE: "BreadcrumbList",
        "itemListElement": [
            {
                _LD_TYPE: "ListItem",
                "position": 1,
                "name": _CANON_NAME,
                "item": canon_url,
            },
            {_LD_TYPE: "ListItem", "position": 2, "name": film.title, "item": url},
        ],
    }
    who = _and_list(directors)
    return {
        "page_title": f"{headline} · CineBrats",
        "share_title": headline,
        "meta_description": (
            f"{label}{by}: why it earns your time, and what to know before "
            "you watch. A spoiler-free CineBrats Watch Guide."
        ),
        "canonical_url": url,
        "og_image": image,
        "jsonld": _ld_json({**_LD_CONTEXT, "@graph": [movie, crumbs]}),
        # The line under the title: who made it and when, then the page's job.
        "deck": (
            ", ".join(str(p) for p in (who, year) if p)
            + (". " if who or year else "")
            + "Why it earns your time, and what to know before you watch."
        ),
        "join_text": (
            f"Join CineBrats to log {film.title}, see where you stand, and "
            "watch with the AI Watch Companion at your side."
        ),
    }


@require_GET
def watch_guide_page(request, tmdb_id):
    """``/f/<tmdb_id>/`` — a film's Watch Guide as a page of its own, open to
    anyone and written to be found by a search. The same body as the member
    drill-in; only the few member-only parts differ (``public_page``).

    A signed-in member is taken to this film in their OWN drill-in, so the
    signed-in experience stays the one they know and a public link shared
    with a member still opens the right guide. ``?public=1`` shows a member
    the page as a stranger gets it.
    """
    film, idx = _canon_film_or_404(tmdb_id)
    user = request.user
    if user.is_authenticated and request.GET.get("public") != "1":
        return redirect(f"/{user.profile_slug}/#/f/{film.tmdb_id}")
    return render(
        request,
        "watch_guide_page.html",
        {**_watch_guide_body_context(film, idx), **_watch_guide_seo(film, request)},
    )


def goals_context(
    user, seen_ids, idx, film_payload, goal_col_ids, goal_film_ids, rich_recs=False
):
    """The My Goals box's context.

    Extracted from ``DiscoverView`` so /canon and the Canon Progress tab render
    the same component from one source. Callers supply what they already have —
    the seen-film ids, the canon index, a per-film payload builder, and the ids
    behind the user's current goals — so nothing is recomputed twice.

    ``rich_recs`` controls what ``goal_recs`` carries for the client re-render.
    /canon sits above the collection grid, so the box's JS can read each film's
    seen state and modal payload straight off the ``.coll__tile`` elements and
    only needs the film ids. A page that embeds the box WITHOUT that grid has no
    tiles to read, so it passes ``rich_recs=True`` to get the seen ids, the
    percentage and the recommended film's payload shipped directly.
    """
    goal_columns = []
    goals_full = False
    goal_recs = {}
    held = []
    if user.is_authenticated:
        # Per Collection: the recommendation is the OLDEST film the user has
        # NOT yet seen. ``goal_recs`` ships each Collection's films ordered by
        # date (as ids) so the client can re-pick the oldest-unseen live —
        # right after a film is logged — without a page reload.
        recs = {}
        for col in Collection.objects.select_related("lens").all():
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
                # Lens + size + a poster run, for the goals table's columns.
                # Chronological by release date, left to right — the strip reads
                # as the collection's own shape. It used to be re-sorted
                # seen-first, which split it into a colour block and a grey
                # block and lost the chronology; seen/unseen is already carried
                # by each poster, and the client greys them from live state.
                "lens": col.lens.singular if col.lens else "",
                "size": total,
                "posters": [
                    {
                        "film_id": m.film_id,
                        "poster": m.film.poster_url,
                        "title": m.film.title,
                        "seen": m.film_id in seen_ids,
                    }
                    for m in ordered
                    if m.film.poster_url
                ][:24],
                "pct": round(100 * seen_ct / total) if total else 0,
                "film": film_payload(rec_m.film, rec_m) if rec_m else None,
                "films": [str(m.film_id) for m in ordered],
                "earned": fmt_points(earned),
            }
        goal_recs = {
            str(pk): {
                "name": r["name"],
                "slug": r["slug"],
                "films": r["films"],
                "lens": r["lens"],
                "size": r["size"],
                "posters": r["posters"][:12],
            }
            for pk, r in recs.items()
        }
        if rich_recs:
            for pk, r in recs.items():
                goal_recs[str(pk)].update(
                    pct=r["pct"],
                    earned=r["earned"],
                    film=r["film"],
                    seen=[fid for fid in r["films"] if int(fid) in seen_ids],
                )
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
                    "coll_lens": rec["lens"],
                    "coll_size": rec["size"],
                    "coll_posters": rec["posters"],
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
        goals_full = len(goal_col_ids) >= MAX_GOALS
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

    return {
        "goal_columns": goal_columns,
        "goals_full": goals_full,
        "goal_recs": goal_recs,
        "goal_slots": held,
        # ``held`` is MAX_GOALS long and carries a None per empty slot, so its
        # length is the number of SLOTS, never the number of goals set. The
        # Lens picker's Goals box prints the latter.
        "goals_set": sum(1 for x in held if x is not None),
        "goal_max": MAX_GOALS,
    }


# Max Collections a user may hold as goals at once (enforced here, not in the
# DB — a per-user row-count cap can't be a column constraint). See CLAUDE.md.
MAX_GOALS = 3


# A card's colour is its Lens, not a random pick, so colour is legible
# information (List/Movement/Auteur) rather than decoration. Auteur and
# Movement are the same warm grays as the Lens header chips elsewhere on the
# site (_LENS_HEADER_GRAYS); List deliberately ISN'T that family's third shade
# — two warm grays at different lightness read as the same colour at a glance,
# so List gets a cool slate instead, a genuine hue change rather than another
# step on the same warm ramp. Ink is computed by _readable_text, never stored,
# so a new colour can't quietly become unreadable. Every pairing clears WCAG AA
# for large text (3:1); the card name is sized accordingly, since a card holds
# nothing else.
CANON_CARD_COLORS = {
    "lists": "#7f8089",  # cool slate — distinct hue from the warm auteur/movement pair
    "movements": _LENS_HEADER_GRAYS["movements"],
    "auteurs": _LENS_HEADER_GRAYS["auteurs"],
}


def _interleave_by_lens(cards):
    """Shuffle the collections but spread the Lenses evenly through the result.

    A plain shuffle clumps: roughly two in three collections are Auteurs, so the
    first screenful comes out all Auteurs often enough to look sorted. Instead
    each Lens is shuffled on its own and then dealt across the whole sequence at
    its own stride, so a Movement or a List keeps turning up rather than sitting
    in a block. Order still changes on every load.
    """
    groups = defaultdict(list)
    for card in cards:
        groups[card["lens"]].append(card)
    spread = []
    for group in groups.values():
        random.shuffle(group)
        # position each item at its fraction through its own group, so a small
        # group is spaced widely and a large one fills the gaps between
        for i, card in enumerate(group):
            spread.append(((i + 0.5) / len(group), random.random(), card))
    spread.sort(key=lambda t: (t[0], t[1]))
    return [card for _, _, card in spread]


class CanonHubView(TemplateView):
    """The rebuilt /canon/: the public hub (``canon_hub.html``; data in
    ``catalog.hub``). Served at ``/canon/?preview=hub`` for now."""

    template_name = "canon_hub.html"

    def get_context_data(self, **kwargs):
        from .hub import hub_context

        ctx = super().get_context_data(**kwargs)
        ctx.update(hub_context())
        ctx.update(_canon_seo(ctx, self.request))
        # A preview is not the page to index; /canon/ still is.
        ctx["hub_preview"] = True
        return ctx


class CanonView(TemplateView):
    """/canon/ — the public introduction to the canon.

    Deliberately the simplest page on the site: the explanation, then one card
    per collection, shuffled. No viewer data of any kind — no goals, no seen
    counts, no score — so it reads the same to a stranger and to a member. The
    member's own progress through the same catalog lives on their page's Canon
    tab, which is a different surface for a different job.

    The shuffle is per request and mixes the Lenses together, so the canon reads
    as one body of films rather than three filing cabinets, and no collection
    keeps a permanent place at the top.
    """

    template_name = "canon.html"

    def dispatch(self, request, *args, **kwargs):
        # The rebuilt page is reachable at ?preview=hub until it is signed off
        # and takes this address over.
        if request.GET.get("preview") == "hub":
            return CanonHubView.as_view()(request, *args, **kwargs)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        from scoring.scoring import get_canon_index

        ctx = super().get_context_data(**kwargs)
        # The learn-more toast + "What is CineBrats?" modal shown to logged-out
        # visitors need these; they used to ride on the browse page, which is
        # gone — /canon is the public canon surface now.
        if not self.request.user.is_authenticated:
            ctx.update(pitch_modal_context())

        # Size and date range per collection, in one query. Campaign-orphaned
        # films are excluded, so these agree with the figures everywhere else.
        years = defaultdict(list)
        for cid, year in CollectionFilm.objects.filter(
            film__orphaned_via_campaign=False
        ).values_list("collection_id", "film__release_date__year"):
            if year:
                years[cid].append(year)
        idx = get_canon_index()
        sizes = idx["coll_size"]

        cards = []
        for c in Collection.objects.select_related("lens"):
            yrs = years.get(c.id, [])
            lo, hi = (min(yrs), max(yrs)) if yrs else (None, None)
            # The name is always broken after its first word — "Alfred" /
            # "Hitchcock" — rather than left to the browser's own wrapping, so
            # every card commits to the same two-line shape regardless of how
            # long the name is. A one-word name (e.g. "Mumblecore") just has no
            # second line; the card's fixed height still reserves the space.
            first, _, rest = c.name.partition(" ")
            cards.append(
                {
                    "name": c.name,
                    "name_first": first,
                    "name_rest": rest,
                    "slug": c.slug,
                    "lens": c.lens.slug,
                    "lens_name": c.lens.singular,
                    "films": sizes.get(c.id, 0),
                    # en dash, and a single year when a collection spans one
                    "span": (
                        "" if lo is None else str(lo) if lo == hi else f"{lo}–{hi}"
                    ),
                    # Raw years for the Filter tool's Decade option — client-side
                    # only, never rendered as text (the "span" string above is
                    # what's shown).
                    "year_lo": lo or "",
                    "year_hi": hi or "",
                }
            )
        cards = _interleave_by_lens(cards)
        for card in cards:
            bg = CANON_CARD_COLORS.get(card["lens"], "#736e64")
            card["bg"] = bg
            card["ink"] = _readable_text(bg)
        ctx["cards"] = cards
        ctx["collection_count"] = len(cards)
        ctx["film_count"] = len(idx["film_ids"])
        ctx["max_points"] = fmt_points(idx["max_score"])

        # The Collections figure is a breakdown, not a bare count: how the 87
        # collections split across the three Lenses, as a proportional bar +
        # legend. Same colours as the cards, so a viewer connects the two.
        by_lens = defaultdict(int)
        lens_names = {}
        for card in cards:
            by_lens[card["lens"]] += 1
            lens_names[card["lens"]] = card["lens_name"] + "s"  # singular -> plural
        total = len(cards) or 1
        # A proportional colour bar, same palette as the cards below — but the
        # breakdown itself carries no visible label or number, so it has to
        # name itself only on hover/focus (see the template's data-tip).
        ctx["lens_breakdown"] = [
            {
                "name": lens_names[slug],
                "count": by_lens[slug],
                "pct": round(100 * by_lens[slug] / total, 2),
                "color": CANON_CARD_COLORS[slug],
            }
            for slug in ("movements", "auteurs", "lists")
            if by_lens.get(slug)
        ]
        all_years = [y for yrs in years.values() for y in yrs]
        ctx["canon_span"] = f"{min(all_years)}–{max(all_years)}" if all_years else ""
        ctx["criteria_faqs"] = _criteria_faqs()
        ctx.update(_canon_seo(ctx, self.request))
        return ctx


def _criteria_faqs():
    """The Criteria modal's content — pulled live from the two /guide FAQ
    entries that explain what CineBrats is and how Collections are built, so
    the modal never drifts from the Guide's own wording. Fixed order,
    independent of each entry's own ``order`` field on /guide."""
    from ops.models import Faq

    order = {
        "What is CineBrats? Who's it for?": 0,
        "How are Collections constructed?": 1,
    }
    faqs = list(Faq.objects.filter(question__in=order.keys(), hidden=False))
    faqs.sort(key=lambda f: order[f.question])
    return faqs


@require_GET
def canon_search(request):
    """The Search tool's film half — the public /canon/ page ships no film
    data up front (that's the whole point of it staying ~100KB), so a film
    query has to hit the server. Collection names are already in the rendered
    card grid and are searched client-side instead.

    Public: an anonymous visitor must be able to search the canon same as a
    member. Scoped to canon films only (a real membership, not orphaned) —
    same rule ``_canon_maps`` uses for the shared film modal.
    """
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"ok": True, "films": []})
    films = (
        Film.objects.filter(orphaned_via_campaign=False, memberships__isnull=False)
        .filter(title__icontains=q)
        .distinct()
        .order_by("title")[:12]
    )
    return JsonResponse(
        {
            "ok": True,
            "films": [
                {
                    "id": f.id,
                    "title": f.title,
                    "year": f.release_date.year if f.release_date else "",
                    "director": f.director or "",
                    # The film's own page, which the canon hub's search opens.
                    "url": reverse("watch_guide_page", args=[f.tmdb_id]),
                }
                for f in films
            ],
        }
    )


@require_GET
def collection_poster_sample(request, collection_slug):
    """A small random sample of one collection's poster URLs — decorative
    filler for a /canon/ card whose name is short enough to leave the bottom
    of the card empty (see the fill-in-idle-space script in canon.html).
    Public, carries no viewer data.
    """
    collection = get_object_or_404(Collection, slug=collection_slug)
    n = min(int(request.GET.get("n") or 8), 12)
    film_ids = list(
        Film.objects.filter(
            memberships__collection=collection, orphaned_via_campaign=False
        )
        .exclude(poster_path="")
        .values_list("id", flat=True)
    )
    sample_ids = random.sample(film_ids, min(n, len(film_ids)))
    posters = [f.poster_url for f in Film.objects.filter(id__in=sample_ids)]
    return JsonResponse({"ok": True, "posters": posters})


def _canon_seo(ctx, request):
    """Title/description/canonical plus an ItemList of every collection, so the
    canon's index is legible to a crawler as a list of things with URLs.

    There is no standalone page per collection to link to — the drill-in on
    this same page IS the collection page, addressed by a URL hash
    (#/c/<slug>) rather than a server route. A crawler won't index those
    individually (a hash fragment is never sent to the server), but naming
    each collection with its address here is still the honest, best-effort
    description of what this page contains.
    """
    url = request.build_absolute_uri(reverse("canon"))
    collections = ctx.get("cards", [])
    summary = (
        f"The CineBrats canon: {ctx.get('film_count', 0)} essential films across "
        f"{len(collections)} curated collections, organised by movement, auteur "
        "and list."
    )
    ld = {
        **_LD_CONTEXT,
        _LD_TYPE: "CollectionPage",
        "name": _CANON_NAME,
        "description": summary,
        "url": url,
        "mainEntity": {
            _LD_TYPE: "ItemList",
            "name": "Collections in the CineBrats canon",
            "numberOfItems": len(collections),
            "itemListElement": [
                {
                    _LD_TYPE: "ListItem",
                    "position": i,
                    "name": c["name"],
                    "url": request.build_absolute_uri(
                        reverse("collection_page", args=[c["slug"]])
                    ),
                }
                for i, c in enumerate(collections, start=1)
            ],
        },
    }
    return {
        "canonical_url": url,
        "meta_description": summary,
        "page_title": "The Film Canon — Movements, Auteurs and Lists · CineBrats",
        "share_title": _CANON_NAME,
        "jsonld": json.dumps(ld, ensure_ascii=False),
    }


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


# A watch date that didn't parse — distinguished from "not supplied" (today) and
# "unknown" (NULL) so a typo is a 400 rather than silently becoming one of those.
_BAD_DATE = object()


def _watch_date_param(raw):
    """Parse the modal's ``watch_date`` field.

    Absent/empty → today. The literal ``"unknown"`` → ``None`` ("seen, but I
    don't remember when"). An ISO date → that day, clamped to not be in the
    future (you cannot have watched a film tomorrow). Anything else → _BAD_DATE.
    """
    raw = (raw or "").strip()
    if not raw:
        return timezone.localdate()
    if raw == "unknown":
        return None
    parsed = parse_date(raw)
    if parsed is None:
        return _BAD_DATE
    return min(parsed, timezone.localdate())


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
    # Optional watch date from the modal. Absent → today (what /logger and the
    # 95% of members who never touch it get); the literal "unknown" → NULL,
    # "seen, but I don't remember when". Only honoured on a NEW log; changing it
    # later goes through accounts.views.set_watch_date.
    watch = _watch_date_param(request.POST.get("watch_date"))
    if watch is _BAD_DATE:
        return JsonResponse({"ok": False, "error": "bad_watch_date"}, status=400)
    # Route through the scoring service: writes UserFilm + ledger event(s) +
    # updates the score cache in one transaction.
    from scoring.mutations import log_film as _log_film

    _log_film(request.user, film, rating, watch_date=watch)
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
def set_watch_date(request, film_id):
    """Change WHEN a member watched a film they've already logged.

    Not a scoring event: the score moved the day they logged it, and that day is
    ``log_date``, which never changes. This only moves the film within the diary
    (or out of it entirely, into "before records were kept", when the date is
    cleared). Returns the stored value so the modal can re-render from the
    server's answer rather than assuming its own optimistic one."""
    uf = UserFilm.objects.filter(user=request.user, film_id=film_id).first()
    if uf is None:
        return JsonResponse({"ok": False, "error": "not_logged"}, status=404)
    watch = _watch_date_param(request.POST.get("watch_date"))
    if watch is _BAD_DATE:
        return JsonResponse({"ok": False, "error": "bad_watch_date"}, status=400)
    UserFilm.objects.filter(pk=uf.pk).update(watch_date=watch)
    return JsonResponse({"ok": True, "watch_date": watch.isoformat() if watch else ""})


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


def apply_guest_import(
    user,
    *,
    films,
    goals,
    paired,
    answers,
    taste_answers=None,
    fav_films=None,
    profile=None,
    new_account=True,
    lb_token=None,
):
    """Idempotently import a guest's locally-saved ratings + goals (and, for a
    taste-pairing sign-up, their three taste answers) into ``user``'s account.

    ``lb_token`` names a ``PendingLetterboxdImport`` the guest stashed before
    signing up (``/onboarding`` step 4); it's claimed here — single-use,
    idempotent — and its import started on the usual background thread.

    The single source of truth for the guest→account save, shared by the
    client-side flush (``guest_import``) and the passwordless magic-link verify.
    Safe + additive: films already logged and goals already set are left
    untouched (existing DB value wins), goals honor the ``MAX_GOALS`` cap, and
    unknown/invalid ids are ignored — so it can run more than once (e.g. the
    magic-link server import plus the same-browser client flush) with no harm.
    Onboarding state is deliberately NOT touched: a fresh account already starts
    at 2 (the welcome toast) and an import must never regress a returning user
    off state 3. Returns ``(imported_films, imported_goals)``.

    ``taste_answers``/``fav_films``/``profile`` are the three extra pieces the
    ``/onboarding`` wizard carries through a guest's browser alongside films/
    goals/answers (see ``accounts.onboarding``) — each optional, each additive
    (never overwrites data the account already has)."""
    films = films if isinstance(films, dict) else {}
    goals = goals if isinstance(goals, list) else []
    answers = answers if isinstance(answers, dict) else {}
    taste_answers = taste_answers if isinstance(taste_answers, dict) else {}
    fav_films = fav_films if isinstance(fav_films, list) else []
    profile = profile if isinstance(profile, dict) else {}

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

    # The 12-question Taste grid (/onboarding step 1) — additive only: an
    # account that already has answers keeps them untouched. Same whole-rows-
    # of-6 rule as the /settings save path (accounts.views._save_taste_answers).
    if taste_answers and not TasteAnswer.objects.filter(user=user).exists():
        valid_types = {
            q.id: q.type
            for q in TasteQuestion.objects.filter(
                is_active=True,
                id__in=[i for i in (_int(k) for k in taste_answers) if i is not None],
            )
        }
        keep = []
        for qid_raw, tmdb_raw in taste_answers.items():
            qid, tmdb_id = _int(qid_raw), _int(tmdb_raw)
            if qid is None or tmdb_id is None or tmdb_id <= 0 or qid not in valid_types:
                continue
            keep.append((qid, tmdb_id, valid_types[qid] == TasteQuestion.Type.DIRECTOR))
        usable = keep[: (len(keep) // TASTE_ROW) * TASTE_ROW]
        if usable:
            TasteAnswer.objects.bulk_create(
                TasteAnswer(
                    user=user,
                    question_id=qid,
                    position=i,
                    answer_person_tmdb_id=tmdb_id if is_person else None,
                    answer_tmdb_id=None if is_person else tmdb_id,
                )
                for i, (qid, tmdb_id, is_person) in enumerate(usable)
            )

    # My Top Ten (/onboarding step 2) — additive only, all-or-nothing (same rule
    # as accounts.views._save_top_ten): a partial list is dropped, not stored.
    if fav_films and not (user.fav_films or []):
        picked = [i for i in (_int(f) for f in fav_films) if i is not None and i > 0]
        if len(picked) == TOP_TEN and len(set(picked)) == TOP_TEN:
            user.fav_films = picked
            user.save(update_fields=["fav_films"])

    # Profile basics (/onboarding step 3) — everything only written if still
    # blank (never clobber something the account already has); avatar always
    # applies since a fresh account's avatar is a random placeholder, not a
    # real choice. Validation mirrors accounts.views._save_about /
    # account_settings exactly (same normalizers + regex validators) so a
    # value that would be rejected on /settings is silently skipped here too,
    # rather than stored invalid.
    if profile:
        from django_countries import countries

        update_fields = []
        # No name is ever stored — a member is known by their username.
        bio = str(profile.get("bio") or "").strip()[
            : user._meta.get_field("bio").max_length
        ]
        if bio and not user.bio:
            user.bio = bio
            update_fields.append("bio")
        # The ONLY field that isn't "write if blank": a fresh account's avatar is
        # a random placeholder rather than a choice, so the wizard's pick should
        # win. On a RETURNING account it is a real choice — leave it alone.
        avatar = str(profile.get("avatar") or "")
        if new_account and avatar and avatars.is_valid(avatar):
            user.avatar = avatar
            update_fields.append("avatar")
        by = _int(profile.get("birth_year"))
        if by is not None and user.birth_year is None:
            from django.utils import timezone as _tz2

            max_year = _tz2.now().year - MIN_AGE
            if MIN_BIRTH_YEAR <= by <= max_year:
                user.birth_year = by
                update_fields.append("birth_year")
        code = str(profile.get("country") or "").strip().upper()
        if code and not user.country and code in {c.code for c in countries}:
            user.country = code
            update_fields.append("country")
        region = str(profile.get("region") or "").strip()[:100]
        if region and not user.region:
            user.region = region
            update_fields.append("region")
        twitter = _normalize_twitter(profile.get("twitter"))
        if twitter and not user.twitter_handle:
            try:
                TWITTER_HANDLE_RE(twitter)
            except ValidationError:
                pass
            else:
                user.twitter_handle = twitter
                update_fields.append("twitter_handle")
        letterboxd = _normalize_letterboxd(profile.get("letterboxd"))
        if letterboxd and not user.letterboxd_username:
            try:
                LETTERBOXD_USERNAME_RE(letterboxd)
            except ValidationError:
                pass
            else:
                user.letterboxd_username = letterboxd
                update_fields.append("letterboxd_username")
        web = str(profile.get("website") or "").strip()
        if web and "://" not in web:
            web = "https://" + web
        if web and not user.website_url:
            try:
                URLValidator()(web)
            except ValidationError:
                pass
            else:
                user.website_url = web
                update_fields.append("website_url")
        if update_fields:
            user.save(update_fields=update_fields)

    # A Letterboxd export stashed before sign-up: claim it and start the import
    # (same worker as the /settings upload). Best-effort — a hiccup here must
    # never fail the sign-up that everything above just completed.
    if lb_token:
        try:
            from accounts.letterboxd import claim_pending

            claim_pending(user, lb_token)
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "pending Letterboxd import claim failed for user %s", user.pk
            )

    return imported_films, imported_goals


@login_required
@require_POST
def guest_import(request):
    """Flush a guest's browser-saved (guest-mode) ratings + goals into their
    account on first sign-in. Idempotent + safe (see ``apply_guest_import``).
    Body is JSON: ``{"films": {film_id: rating}, "goals": [collection_id, ...],
    "paired": bool, "answers": {...}, "taste_answers": {question_id: tmdb_id},
    "fav_films": [tmdb_id, ...], "profile": {"bio", "avatar", "birth_year",
    "country", "region", "twitter", "letterboxd", "website"}}`` — the last three are the ``/onboarding`` wizard's extra
    carry-through."""
    import json

    try:
        data = json.loads(request.body.decode() or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False}, status=400)
    films = data.get("films") if isinstance(data.get("films"), dict) else {}
    goals = data.get("goals") if isinstance(data.get("goals"), list) else []
    paired = bool(data.get("paired"))
    answers = data.get("answers") if isinstance(data.get("answers"), dict) else {}
    taste_answers = (
        data.get("taste_answers") if isinstance(data.get("taste_answers"), dict) else {}
    )
    fav_films = data.get("fav_films") if isinstance(data.get("fav_films"), list) else []
    profile = data.get("profile") if isinstance(data.get("profile"), dict) else {}
    lb_token = data.get("lb_token") if isinstance(data.get("lb_token"), str) else None
    user = request.user
    # Signing in with an email/Google/Apple that ALREADY has an account is a
    # log-in, not a sign-up: the wizard's answers must not overwrite what that
    # account already holds. apply_guest_import is additive everywhere else, so
    # this only governs the avatar — and it tells the client, which says so.
    #
    # The flag is set by accounts.signals.flag_new_signup, which rides allauth's
    # user_signed_up — fired once, at creation, by every path (social AND the
    # magic link). Exact, where the date_joined window this used to use was a
    # guess that got a re-signup within the hour wrong.
    new_account = bool(request.session.pop("cb_new_account", False))

    imported_films, imported_goals = apply_guest_import(
        user,
        films=films,
        goals=goals,
        paired=paired,
        answers=answers,
        taste_answers=taste_answers,
        fav_films=fav_films,
        profile=profile,
        lb_token=lb_token,
        new_account=new_account,
    )

    # If a stashed Letterboxd export was just claimed, hand back the run it
    # became so the wizard can open its progress modal and poll it.
    lb_import_id = None
    if lb_token:
        from accounts.models import PendingLetterboxdImport

        lb_import_id = (
            PendingLetterboxdImport.objects.filter(token=lb_token, claimed_by=user)
            .values_list("import_row_id", flat=True)
            .first()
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
            "lb_import_id": lb_import_id,
            "returning": not new_account,
            "score": fmt_points(score),
            "pct": f"{pct}%",
        }
    )


# --- Logger (/logger/) — fast drag-to-rate onboarding ----------------------


def _logger_collections(film_ids):
    """(names, ids) for the given films — the real memberships.

    ``names`` is ``{film_id: [{"name", "lens", "slug"}, ...]}`` and ``ids`` is
    ``{film_id: [collection_id, ...]}``, the latter so the client can deplete
    the right collections as films are logged/dismissed (the "exhausted"
    dropdown state).

    The slug matters: the shared film modal turns each collection into a link
    to it, and anything without one renders as dead plain text. These used to
    be bare "Name (Lens)" STRINGS, so every modal opened from the Logger — and
    from the profile timeline, which shares this builder — listed its
    collections unlinked while the rest of the site linked them.
    """
    names, ids = defaultdict(list), defaultdict(list)
    for cf in CollectionFilm.objects.filter(film_id__in=list(film_ids)).select_related(
        "collection", "collection__lens"
    ):
        lens = cf.collection.lens.name
        sing = lens[:-1] if lens.endswith("s") else lens
        names[cf.film_id].append(
            {
                "name": cf.collection.name,
                "lens": sing,
                "slug": cf.collection.slug,
            }
        )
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
        # Two shapes, two consumers: the Logger's own "Belongs to N Collections"
        # tooltip wants the lens alongside the name, while the shared modal
        # takes the site-wide {name, slug} contract and links each one.
        "collections": names,
        "collections_json": json.dumps(
            [{"name": c["name"], "slug": c["slug"]} for c in names],
            ensure_ascii=False,
        ),
        "collection_ids": (coll_ids or {}).get(f.id, []),
        "rating": str(rating) if rating not in (None, "") else "",
        "seen": seen,
    }


def _logger_payload(films, idx, coll_map, coll_ids=None):
    """The per-film dicts for the pool (Section 1) — unseen films."""
    return [_modal_payload(f, idx, coll_map, coll_ids=coll_ids) for f in films]


def _unseen(user, collection_id=None, exclude_ids=()):
    """The films the batch grid may draw from: posters only, in at least one
    Collection (a film in none is not in the canon), not already logged by
    this member, and not one of ``exclude_ids``.

    "Haven't seen" skips are client-side only (in-memory, reset on refresh);
    the Logger passes them here as ``exclude_ids``. Nothing is persisted.
    """
    members = CollectionFilm.objects.all()
    if collection_id:
        members = members.filter(collection_id=collection_id)
    member_ids = members.values_list("film_id", flat=True)

    qs = (
        Film.objects.filter(id__in=member_ids)
        .exclude(poster_path__isnull=True)
        .exclude(poster_path="")
        .exclude(seen_by__user=user)
    )
    if exclude_ids:
        qs = qs.exclude(id__in=list(exclude_ids))
    return qs


def _pick_unseen(user, n, collection_id=None, exclude_ids=()):
    """``n`` random unseen films — one batch of the grid."""
    return list(_unseen(user, collection_id, exclude_ids).order_by("?")[:n])


@method_decorator(ensure_csrf_cookie, name="dispatch")
class LoggerView(TemplateView):
    """The signed-in batch-logging tool (``/logger/``): a grid of unseen films to
    rate quickly, filterable to any Collection. Login is enforced by
    ops.middleware.LoginRequiredMiddleware, same as every other member-only page."""

    template_name = "logger.html"
    # One batch. The grid used to let a member choose 10/25/50/75/100 before
    # they could log anything — a question about pagination asked ahead of
    # the work. It shows a batch and offers Load more, like the editor.
    POOL = 25
    # The dropdown always pre-selects the spine — the list every member is most
    # likely to have seen films from; they can switch to any Collection or
    # "All films".
    FIRST_DEFAULT_COLLECTION = "Greatest 250 Films of All Time"

    def _first_default_collection(self):
        """Pre-select the spine list (the dropdown lets you change it). Falls back
        to whatever is flagged ``is_spine`` if it has been renamed, which is a
        sturdier match than the title."""
        return (
            Collection.objects.filter(
                name__iexact=self.FIRST_DEFAULT_COLLECTION
            ).first()
            or Collection.objects.filter(is_spine=True).first()
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        idx = catalog_index()
        default_coll = self._first_default_collection()
        default_filter_id = default_coll.id if default_coll else None
        unseen = _unseen(user, default_filter_id)
        films = list(unseen.order_by("?")[: self.POOL])
        coll_map, coll_ids = _logger_collections([f.id for f in films])
        pool = _logger_payload(films, idx, coll_map, coll_ids)
        ctx["pool_films"] = pool
        ctx["pool_json"] = mark_safe(json.dumps(pool, ensure_ascii=False))
        ctx["pool_size"] = self.POOL
        # What Load more has left to offer, so the button can say so on the
        # first paint rather than only after the first fetch. (For a guest it
        # ignores the films they rated in localStorage, which the server
        # cannot see; every later count comes back from the endpoint, which
        # is told about them.)
        ctx["pool_remaining"] = max(0, unseen.count() - len(films))
        # Edit mode's page size, rendered rather than written twice: its
        # "Show all" hides itself when only one more page is left, and a
        # page that disagreed with the endpoint would hide it a batch early
        # or leave it offering nothing new. Same reasoning as ``pool_size``.
        ctx["edit_page"] = _EDIT_PAGE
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
        # Guide anchors for the two terms Any Film mode names. Looked up, not
        # hardcoded — the slug is minted from the question text.
        from ops.models import Faq

        ctx["canon_faq_url"] = Faq.url_for("CineBrats canon")
        ctx["score_faq_url"] = Faq.url_for("Cinephilia Score")
        ctx["default_filter_id"] = default_filter_id or ""
        ctx["default_filter_name"] = default_coll.name if default_coll else "All films"
        # every film the user has logged, most-recently-logged first (full modal
        # payload). Ordered by log_date — this is the logger's own record of what
        # it just did, not a watch diary.
        logged = list(
            UserFilm.objects.filter(user=user)
            .select_related("film")
            .order_by("-log_date")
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
        agg = UserFilm.objects.filter(user=user).aggregate(
            n=Count("id"), a=Avg("rating")
        )
        ctx["rating_count"] = agg["n"]
        ctx["rating_avg"] = round(float(agg["a"]), 2) if agg["a"] is not None else None
        return ctx


def logger_films(request):
    """JSON: a fresh batch of random unseen films (poster + info). Used to refill
    the pool after a rating and to repopulate it when the filter changes.
    Signed-in only, same as /logger/ itself."""
    # "Show all" asks for the whole remaining pool in one go — the member said
    # outright that they want the lot, so the per-request ceiling below (which
    # exists to stop a stray `n=99999` costing a thousand rows nobody asked
    # for) does not apply to it.
    show_all = request.GET.get("all") == "1"
    try:
        # A generous ceiling on one request; the grid asks for ``POOL`` at a
        # time and the modal's replenish asks for one.
        n = max(1, min(int(request.GET.get("n", 1)), 100))
    except (TypeError, ValueError):
        n = 1
    coll = request.GET.get("collection") or ""
    collection_id = int(coll) if coll.isdigit() else None
    exclude = [int(x) for x in request.GET.getlist("exclude") if x.isdigit()]
    idx = catalog_index()
    unseen = _unseen(request.user, collection_id, exclude)
    films = list(unseen.order_by("?") if show_all else unseen.order_by("?")[:n])
    coll_map, coll_ids = _logger_collections([f.id for f in films])
    return JsonResponse(
        {
            "films": _logger_payload(films, idx, coll_map, coll_ids),
            # What is left AFTER this batch, so Load more can say how many
            # more there are rather than only whether there are any.
            "remaining": max(0, unseen.count() - len(films)),
        }
    )


# One screenful of the member's own log. A Letterboxd import can leave
# thousands of rows, so edit mode pages rather than shipping the lot; 60 is
# about three scrolls of dense rows, which is enough to work through a filter
# without asking for more on nearly every pass.
_EDIT_PAGE = 60


def _canon_tip(idx, film_id):
    """What the "In canon" chip says when you point at it.

    The chip states a fact with no size to it — a film in one collection and a
    film in nine wear the same mark — so the tooltip is where the membership
    count and the points it is worth live. Built here rather than in the page
    because a points figure has exactly one format (``fmt_points``) and a
    count has another (``commas``), and both of them already live on this
    side of the wire.
    """
    n = idx["centrality"].get(film_id, 0)
    points = fmt_points(idx["value"].get(film_id, 0))
    return "Belongs to {} {} in the CineBrats canon. Worth {} {}.".format(
        commas(n),
        "collection" if n == 1 else "collections",
        points,
        "point" if points == "1.00" else "points",
    )


def _logged_rows(qs, idx):
    """Row dicts for edit mode: what one line of the editor needs and no more.

    Deliberately thinner than ``_modal_payload`` — this list can run to
    thousands of rows, and none of the modal's furniture (collections,
    trailer, reviews, overview) is shown on a line you are only re-rating or
    re-dating.
    """
    return [
        {
            "film_id": uf.film_id,
            "title": uf.film.title,
            "year": uf.film.release_date.year if uf.film.release_date else "",
            "poster_url": uf.film.poster_url,
            # Two decimals, the slider's own granularity, so the number the
            # row shows is the number the slider is sitting on.
            "rating": f"{uf.rating:.2f}" if uf.rating is not None else "",
            # "" is a real, meaningful value here: seen, but the member does
            # not remember when. It is not a missing field.
            "watch_date": uf.watch_date.isoformat() if uf.watch_date else "",
            "canon": uf.film_id in idx["canon_film_ids"],
            # Only a canon film has a chip to hang it on.
            "canon_tip": (
                _canon_tip(idx, uf.film_id)
                if uf.film_id in idx["canon_film_ids"]
                else ""
            ),
        }
        for uf in qs
    ]


@login_required
@require_GET
def logger_logged(request):
    """JSON: the films this member has already logged, for the Logger's edit mode.

    The other two modes answer "what have I not logged yet"; this one answers
    "what did I get wrong". It is the member's OWN rows only — there is no
    viewer parameter and no way to ask for anyone else's.

    Three filters, all narrowing the same queryset: ``watched`` (a year, or
    ``unknown`` for the films logged with no date), ``released`` (a year), and
    the rating, as a ``rmin``/``rmax`` pair of inclusive bounds (or
    ``rated=none`` for the films logged without one). The years and the bands
    the controls offer come back with the first page, drawn from this
    member's own rows, so a control can never offer a choice that would
    return nothing.

    ``sort`` picks one of ``_EDIT_SORTS`` — one sort, not a stack. It
    defaults to newest-watched first with the undated LAST, which differs
    from ``accounts.views._DIARY_ORDER`` on purpose: Postgres sorts NULLs
    first under a plain ``-watch_date``, which would open the editor on the
    films that have no date at all rather than on the ones most recently
    seen. Every sort puts its own missing values last for the same reason.
    """
    rows = UserFilm.objects.filter(user=request.user).select_related("film")

    watched = (request.GET.get("watched") or "").strip()
    if watched == "unknown":
        rows = rows.filter(watch_date__isnull=True)
    elif watched.isdigit():
        rows = rows.filter(watch_date__year=int(watched))

    released = (request.GET.get("released") or "").strip()
    if released.isdigit():
        rows = rows.filter(film__release_date__year=int(released))

    # The rating filter is a MIN and a MAX, not a band name — the bands are
    # the stops the control offers, and the endpoint only ever sees the pair
    # of bounds they resolve to, so a different set of stops needs no change
    # here. Both bounds are inclusive and exact to two decimals, which is the
    # field's own precision: see ``accounts.bands`` for why that matters.
    rmin = _rating_bound(request.GET.get("rmin"))
    rmax = _rating_bound(request.GET.get("rmax"))
    if (request.GET.get("rated") or "").strip() == "none":
        rows = rows.filter(rating__isnull=True)
    else:
        if rmin is not None:
            rows = rows.filter(rating__gte=rmin)
        if rmax is not None:
            rows = rows.filter(rating__lte=rmax)

    sort = (request.GET.get("sort") or "").strip()
    if sort not in _EDIT_SORTS:
        sort = _EDIT_SORT_DEFAULT

    try:
        page = max(1, int(request.GET.get("page", 1)))
    except (TypeError, ValueError):
        page = 1
    start = (page - 1) * _EDIT_PAGE

    # The editor's own "Show all": everything from here to the end of the log
    # in one answer. A member with two thousand rows who wants to work through
    # the lot should not have to click a button thirty times to be allowed to.
    page_size = None if request.GET.get("all") == "1" else _EDIT_PAGE

    if sort == "title":
        total, window = _title_page(rows, start, page_size)
    else:
        rows = rows.order_by(*_EDIT_SORTS[sort])
        total = rows.count()
        window = list(
            rows[start:] if page_size is None else rows[start : start + page_size]
        )

    idx = get_canon_index()
    payload = {
        "ok": True,
        "films": _logged_rows(window, idx),
        "total": total,
        "has_more": start + len(window) < total,
    }
    # The year lists describe the member's whole log, not the filtered slice —
    # otherwise choosing a year would erase every other year from the control
    # and strand them there. Sent with the first page only; later pages are
    # the same question asked again.
    if page == 1:
        payload["watch_years"] = _years(
            UserFilm.objects.filter(user=request.user, watch_date__isnull=False).dates(
                "watch_date", "year", order="DESC"
            )
        )
        payload["release_years"] = _years(
            Film.objects.filter(seen_by__user=request.user, release_date__isnull=False)
            .dates("release_date", "year", order="DESC")
            .distinct()
        )
        payload["undated"] = UserFilm.objects.filter(
            user=request.user, watch_date__isnull=True
        ).count()
        # The bands are sent, not hardcoded in the page: they are the same
        # bands the profile groups a member's films by, and one definition is
        # the only way those two can still agree a year from now.
        payload["rating_bands"] = [
            {"min": f"{lo:.2f}", "max": f"{hi:.2f}", "label": phrase, "range": rng}
            for lo, hi, phrase, rng in RATING_BANDS
        ]
        payload["unrated"] = UserFilm.objects.filter(
            user=request.user, rating__isnull=True
        ).count()
        payload["sorts"] = [
            {"value": key, "label": label} for key, label in _EDIT_SORT_LABELS
        ]
    return JsonResponse(payload)


# A bulk edit is sent in chunks rather than as one request for every row the
# member has selected. Each film in a chunk is a separate transaction with its
# own canon lock, so a single request holding a thousand of them would sit well
# past the dyno's 30-second ceiling and die with nothing said. The client walks
# the selection in slices of this size and accumulates the answers.
_BULK_MAX = 100

# "This field was not sent" — distinct from every value the field can hold,
# including the empty one, which on a watch date is the real and common answer
# "seen, but I don't remember when".
_NO_CHANGE = object()


class _BulkError(Exception):
    """A bulk request that cannot be carried out, carrying the code to answer
    with. Raised by the parser so the view stays one guard clause rather than
    a dozen early returns threaded through the work itself."""

    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def _bulk_plan(request, data):
    """Turn a bulk request body into ``(rows, rating, watch, tracks, unlog)``.

    Everything that can be refused is refused HERE, before a single row is
    written — which is the only way a partially-applied batch stays
    impossible. ``_NO_CHANGE`` is the watch date that was never sent.
    """
    from tracks.models import Track

    if not isinstance(data, dict):
        raise _BulkError("bad_request")

    raw_ids = data.get("film_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise _BulkError("no_films")
    if len(raw_ids) > _BULK_MAX:
        raise _BulkError("too_many")
    try:
        ids = {int(x) for x in raw_ids}
    except (TypeError, ValueError) as exc:
        raise _BulkError("bad_request") from exc

    # The member's OWN logged rows and nothing else. An id that is not one of
    # theirs is dropped rather than refused: the page it came from may simply
    # be out of date, and failing the whole batch over one stale row would be
    # the worse answer.
    rows = list(
        UserFilm.objects.filter(user=request.user, film_id__in=ids).select_related(
            "film"
        )
    )
    if not rows:
        raise _BulkError("no_films")

    # Unlogging is not a fifth thing you can do alongside the others: there
    # would be nothing left to carry a rating or a date. Tracks still apply —
    # "this doesn't belong in my log, but keep it in the list" is real.
    unlog = bool(data.get("unlog"))
    rating = None if unlog else _bulk_rating(data.get("rating"))
    watch = _NO_CHANGE if unlog else _bulk_watch(data)

    slugs = data.get("tracks")
    tracks = (
        list(Track.objects.filter(user=request.user, slug__in=slugs))
        if isinstance(slugs, list) and slugs
        else []
    )

    if rating is None and watch is _NO_CHANGE and not unlog and not tracks:
        raise _BulkError("no_changes")
    return rows, rating, watch, tracks, unlog


def _bulk_rating(raw):
    """The rating to give every selected film, or ``None`` for "leave them"."""
    if raw in (None, ""):
        return None
    try:
        rating = Decimal(str(raw)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError) as exc:
        raise _BulkError("bad_rating") from exc
    if not (RATING_MIN <= rating <= RATING_MAX):
        raise _BulkError("bad_rating")
    return rating


def _bulk_watch(data):
    """The watch date to set, or ``_NO_CHANGE`` when the key was never sent.

    Absent means "leave it"; ``"unknown"`` means the member is saying they do
    not remember, which is a real value and stores as NULL. Those two are
    different answers and the body can tell them apart.
    """
    if "watch_date" not in data or data["watch_date"] is None:
        return _NO_CHANGE
    watch = _watch_date_param(str(data["watch_date"]))
    if watch is _BAD_DATE:
        raise _BulkError("bad_watch_date")
    return watch


def _bulk_track(tracks, full, film, done, errors):
    """Put one film in each chosen track, skipping any already known full."""
    from tracks import services as track_services

    for track in tracks:
        if track.pk in full:
            continue
        try:
            track_services.add_film(track, film=film)
            done["tracked"] += 1
        except track_services.TrackError as exc:
            # A cap is a fact about the TRACK, not about this film — once it
            # is hit, stop offering the rest of the selection to it and say
            # so once rather than once per film.
            full.add(track.pk)
            errors.append(f"{track.title}: {exc}")
        except Exception:
            errors.append(f"{track.title}: that film could not be added.")


@login_required
@require_POST
def logger_bulk(request):
    """Apply one set of changes to many of the member's logged films at once.

    Edit mode already fixes a rating, a date or a mistaken log one row at a
    time. This is the same three corrections plus "put these in a Track",
    applied to a selection — the point being an imported log, where the same
    fix is owed to forty films and doing it forty times is the reason it never
    gets done.

    **What it means for the ledger** — the question CLAUDE.md says to answer
    before any bulk write exists. It means nothing new, deliberately: every
    film goes through the ordinary ``scoring.mutations`` calls, one at a time,
    exactly as the single-row controls do, and there is no batched score
    event. In practice that is quieter than it sounds, because every film here
    is ALREADY LOGGED:

    * a rating change is a re-rate, and ``log_film`` returns no event for one;
    * a watch date has never been a scoring event;
    * an unlog is, so forty unlogs put forty rows on the Scoring Timeline —
      which is right. Forty separate things happened to the score, and a
      single "bulk edit" row would hide which films they were.

    Tracks never touch scoring at all (different table), so they add nothing
    either way.

    The body is JSON, parsed and wholly validated by ``_bulk_plan`` before any
    row is touched — a batch that would be refused must be refused before it
    is half applied.
    """
    from scoring.mutations import log_film as _log_film
    from scoring.mutations import unlog_film as _unlog_film

    try:
        data = json.loads(request.body.decode() or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "bad_request"}, status=400)
    try:
        rows, rating, watch, tracks, unlog = _bulk_plan(request, data)
    except _BulkError as exc:
        return JsonResponse({"ok": False, "error": exc.code}, status=exc.status)

    done = {"rated": 0, "dated": 0, "unlogged": 0, "tracked": 0}
    errors = []
    full = set()
    for uf in rows:
        # Tracks first: a film on its way out of the log may be exactly what
        # the member wants kept in a list, and once it is unlogged the row
        # this loop is holding describes something that is no longer there.
        if tracks:
            _bulk_track(tracks, full, uf.film, done, errors)
        if unlog:
            _unlog_film(request.user, uf.film)
            done["unlogged"] += 1
            continue
        if rating is not None:
            _log_film(request.user, uf.film, rating)
            done["rated"] += 1
        if watch is not _NO_CHANGE:
            UserFilm.objects.filter(pk=uf.pk).update(watch_date=watch)
            done["dated"] += 1

    resp = {
        "ok": True,
        "film_ids": [uf.film_id for uf in rows],
        # Echoed so the rows re-render from what the database took, not from
        # what the page sent — the rule every single-row control here follows.
        "rating": str(rating) if rating is not None else "",
        "watch_date": "" if watch in (None, _NO_CHANGE) else watch.isoformat(),
        "errors": errors,
        **done,
    }
    resp.update(user_numbers(request.user))
    return JsonResponse(resp)


@login_required
@require_GET
def logger_tracks(request):
    """The member's own tracks, for edit mode's bulk "Add to tracks" list.

    ``tracks.views.tracks_for_film`` answers the same question for ONE film
    (and flags which tracks already hold it); a selection has no single answer
    to that, so this is the plain list.
    """
    from tracks.models import Track

    return JsonResponse(
        {
            "ok": True,
            "tracks": [
                {"slug": t.slug, "title": t.title, "count": t.entries.count()}
                for t in Track.objects.filter(user=request.user)
            ],
        }
    )


# One sort, not a stack — picking a second would mean explaining precedence
# in a control that exists to be used without thinking. Each ends with a
# tiebreak that cannot itself tie (the pk), so a page boundary never repeats
# or drops a row; and each puts its own missing values LAST, because a member
# opening the editor wants the films it can tell them about first.
_EDIT_SORTS = {
    "watched": (F("watch_date").desc(nulls_last=True), "-log_date", "-id"),
    "rating": (F("rating").desc(nulls_last=True), "film__title", "id"),
    "released": (F("film__release_date").desc(nulls_last=True), "film__title", "id"),
    # Sorted in Python — see _title_page.
    "title": (),
}
_EDIT_SORT_DEFAULT = "watched"
_EDIT_SORT_LABELS = [
    ("watched", "Watch date (newest)"),
    ("title", "Title (A–Z)"),
    ("rating", "Rating (highest)"),
    ("released", "Release date (newest)"),
]


def _title_page(rows, start, page_size=_EDIT_PAGE):
    """``(total, window)`` for the title sort, ordered in PYTHON.

    Alphabetical order here is ``catalog.sorting.film_sort_key`` — a leading
    article set aside and the title accent-folded, the same rule the canon's
    own names follow. That rule knows about forty articles across six
    languages and does not survive translation into a SQL expression, so the
    choice is between one definition of the alphabet and two. This reads id +
    title for the member's own log (a few thousand rows at most, no join) and
    pages the sorted ids.
    """
    ordered = sorted(
        rows.values_list("id", "film__title"), key=lambda r: film_sort_key(r[1])
    )
    rest = ordered[start:] if page_size is None else ordered[start : start + page_size]
    page_ids = [pk for pk, _title in rest]
    at = {pk: i for i, pk in enumerate(page_ids)}
    window = sorted(
        UserFilm.objects.filter(id__in=page_ids).select_related("film"),
        key=lambda uf: at[uf.id],
    )
    return len(ordered), window


def _rating_bound(raw):
    """A rating bound off the query string, or ``None`` for "no bound".

    Anything that is not a number in 0–1 is dropped rather than erroring: a
    filter control is not a place to 400 a member.
    """
    try:
        v = Decimal(str(raw))
    except (TypeError, ValueError, InvalidOperation):
        return None
    return v if Decimal(0) <= v <= Decimal(1) else None


def _years(dates):
    """``.dates()`` hands back date objects; the filter controls want years."""
    return [d.year for d in dates]


# A screenful of TMDB hits — what the Logger's single-film list and the top
# bar's quick-log both show.
_LOGGER_SEARCH_MAX = 12

# The search payload carries no director, so a film we do NOT already hold
# costs one credits call to name one. Run in parallel and capped at the
# screenful, so the ceiling is one call per row shown and no more; a row whose
# call fails simply shows no director rather than failing the search.
_DIRECTOR_LOOKUP_MAX = _LOGGER_SEARCH_MAX


def _tmdb_directors(tmdb_ids):
    """``{tmdb_id: "Director Name"}`` for films we do not hold."""
    wanted = tmdb_ids[:_DIRECTOR_LOOKUP_MAX]
    if not wanted:
        return {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(zip(wanted, pool.map(movie_directors, wanted)))


@require_GET
def logger_search(request):
    """JSON: TMDB title search for the Logger's Single Film mode.

    The batch grid can only offer films the canon already holds; this searches
    all of TMDB so a member can log anything they've seen. Every hit carries
    the three things the shared result row shows — its DIRECTOR, whether it is
    in the CANON, and whether this member has already LOGGED it — so the list
    answers "which one is it, and what will picking it do" before the click.

    Cost: one search call, two local queries, and one credits call per film we
    do NOT already hold (see ``_tmdb_directors``; the search payload carries no
    director). It used to be a single call; the client's debounce is what keeps
    that from being per-keystroke.

    Signed-in only, same as /logger/ itself. A TMDB failure degrades to an empty
    result list rather than an error — the same contract favorites_search uses.
    """
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"results": []})
    try:
        raw = search_movie(q)
    except Exception:
        return JsonResponse({"results": []})
    # A film with no release date can never be ingested (sync_film refuses it,
    # our ingestion rule), so offering it would be a row that only ever fails
    # when clicked. Drop those before taking the screenful.
    hits = [m for m in raw if m.get("id") and (m.get("release_date") or "").strip()]
    hits = hits[:_LOGGER_SEARCH_MAX]
    tmdb_ids = [m["id"] for m in hits]

    held, directors = {}, {}
    for tmdb_id, film_id, director in Film.objects.filter(
        tmdb_id__in=tmdb_ids
    ).values_list("tmdb_id", "id", "director"):
        held[tmdb_id] = film_id
        # A film we already hold knows its own director, so most rows are free.
        directors[tmdb_id] = director or ""
    directors.update(_tmdb_directors([i for i in tmdb_ids if i not in directors]))

    seen = set(
        UserFilm.objects.filter(
            user=request.user, film_id__in=held.values()
        ).values_list("film_id", flat=True)
    )
    # Being in the canon is what decides whether logging it moves the score.
    # The index is the authority — a film we hold but that sits in no
    # collection, or that a campaign orphaned, is NOT in it.
    canon_ids = get_canon_index()["canon_film_ids"]
    return JsonResponse(
        {
            "results": [
                {
                    "tmdb_id": m["id"],
                    "title": m.get("title") or m.get("original_title") or "",
                    "year": (m.get("release_date") or "")[:4],
                    "director": directors.get(m["id"], ""),
                    "seen": held.get(m["id"]) in seen,
                    "canon": held.get(m["id"]) in canon_ids,
                }
                for m in hits
            ]
        }
    )


# The "New in theatres" row under Single Film mode's search box: ONE clean
# row of posters, so the pane isn't bare before a search — never a wall of
# suggestions. The pick is TMDB Discover (popularity over the last ~75 days,
# with a vote floor), cached site-wide: the set is the same for every member
# and changes by the day, not the request. Only the seen/canon marks are
# per-viewer, and those are two local queries.
_NEW_RELEASES_MAX = 8
_NEW_RELEASES_CACHE_KEY = "logger_new_releases:v1"
_NEW_RELEASES_TTL = 60 * 60 * 6
_NEW_RELEASES_EMPTY_TTL = 60 * 10  # an outage is retried soon, not cached all day


def _new_release_pool():
    """The cached, viewer-free candidate list: ``[{tmdb_id,title,year,poster}]``.
    A film with no poster can't be a tile, and one with no release date can't
    be ingested (``sync_film`` refuses it), so neither is offered."""
    pool = cache.get(_NEW_RELEASES_CACHE_KEY)
    if pool is not None:
        return pool
    try:
        raw = discover_recent()
    except Exception:
        raw = []
    pool = []
    for m in raw:
        if not (
            m.get("id")
            and m.get("poster_path")
            and (m.get("release_date") or "").strip()
        ):
            continue
        pool.append(
            {
                "tmdb_id": m["id"],
                "title": m.get("title") or m.get("original_title") or "",
                "year": (m.get("release_date") or "")[:4],
                "poster": f"https://image.tmdb.org/t/p/w342{m['poster_path']}",
            }
        )
        if len(pool) >= _NEW_RELEASES_MAX:
            break
    cache.set(
        _NEW_RELEASES_CACHE_KEY,
        pool,
        _NEW_RELEASES_TTL if pool else _NEW_RELEASES_EMPTY_TTL,
    )
    return pool


@login_required
@require_GET
def logger_new_releases(request):
    """JSON: the row of recent popular films offered under the Single Film
    search box, each marked ``seen`` (this member has logged it) and ``canon``
    (logging it moves the score) exactly as ``logger_search`` marks its rows.
    Picking one goes through ``logger_add_film`` like any search hit."""
    pool = _new_release_pool()
    tmdb_ids = [m["tmdb_id"] for m in pool]
    held = dict(Film.objects.filter(tmdb_id__in=tmdb_ids).values_list("tmdb_id", "id"))
    seen = set(
        UserFilm.objects.filter(
            user=request.user, film_id__in=held.values()
        ).values_list("film_id", flat=True)
    )
    canon_ids = get_canon_index()["canon_film_ids"]
    return JsonResponse(
        {
            "results": [
                {
                    **m,
                    "seen": held.get(m["tmdb_id"]) in seen,
                    "canon": held.get(m["tmdb_id"]) in canon_ids,
                }
                for m in pool
            ]
        }
    )


# The second row under the Single Film search box: a random handful FROM THE
# CANON, fresh on every page load. Drawn locally — these are films we hold —
# so it costs no TMDB call. Films the member has NOT logged are preferred,
# since the row exists to be logged from; it falls back to the whole canon
# when fewer than a row remain.
_CANON_SAMPLE_MAX = 8


@login_required
@require_GET
def logger_canon_sample(request):
    """JSON: ``_CANON_SAMPLE_MAX`` random canon films with a poster, each
    marked ``seen``. A tile opens the film's modal by pk (``film_modal_data``),
    so no ingest step is needed — the film is already ours."""
    canon_ids = get_canon_index()["canon_film_ids"]
    seen = set(
        UserFilm.objects.filter(user=request.user, film_id__in=canon_ids).values_list(
            "film_id", flat=True
        )
    )
    pool = [i for i in canon_ids if i not in seen]
    if len(pool) < _CANON_SAMPLE_MAX:
        pool = list(canon_ids)
    rng = random.SystemRandom()
    # Over-draw a little so a film without a poster can be skipped without
    # leaving the row short.
    picks = rng.sample(pool, min(len(pool), _CANON_SAMPLE_MAX * 2))
    films = {
        f.pk: f
        for f in Film.objects.filter(pk__in=picks).exclude(poster_path__isnull=True)
    }
    results = []
    for pk in picks:
        f = films.get(pk)
        if not f or not f.poster_path:
            continue
        results.append(
            {
                "film_id": f.pk,
                "tmdb_id": f.tmdb_id,
                "title": f.title,
                "year": str(f.release_date.year) if f.release_date else "",
                "poster": f"https://image.tmdb.org/t/p/w342{f.poster_path}",
                "seen": f.pk in seen,
            }
        )
        if len(results) >= _CANON_SAMPLE_MAX:
            break
    return JsonResponse({"results": results})


# A screenful. Long enough that a common word still reaches past the films we
# hold into TMDB's half, short enough to scan without scrolling twice.
_TOP_SEARCH_MAX = 16

# A short is 40 minutes or under — the Academy's line, and the one that keeps
# a 42-minute featurette out of the argument. TMDB's SEARCH payload carries
# neither a runtime nor a short flag (and TMDB has no Short genre), so the
# only honest way to tell is to ask each candidate for its details. That is a
# call apiece, which is why the number we ask about is capped: a title search
# returns a long tail of making-ofs, and we only need enough survivors to
# fill the list.
_FEATURE_MINUTES = FEATURE_MINUTES  # the canon's own line (catalog.models)
_TMDB_DETAIL_MAX = 10


def _features_only(hits):
    """``hits`` minus the shorts, by runtime.

    One detail call per hit, run together rather than in series — ten of them
    end to end would be most of a second on their own. A call that fails, or
    a film TMDB has no runtime for, is KEPT: missing data is not evidence
    that something is a short, and losing a real film to a hiccup is the
    worse error here.
    """
    if not hits:
        return []

    def runtime(hit):
        try:
            return (get_movie(hit["id"]) or {}).get("runtime")
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        runtimes = list(pool.map(runtime, hits))
    return [h for h, r in zip(hits, runtimes) if not r or r >= _FEATURE_MINUTES]


def _tmdb_half(query, already_held, room):
    """The TMDB side of ``top_search``: result rows for films we do NOT hold.

    ``already_held`` is the set of TMDB ids the local half already returned —
    the same film must appear once, and it appears as the copy with a real pk.
    ``room`` is how many rows are left in the answer; at or below zero the
    whole TMDB call is skipped, since nothing it returned could be shown.

    An outage returns nothing rather than raising: the local half is still a
    useful answer, and the client has no better move than showing it.
    """
    if room <= 0:
        return []
    try:
        hits = search_movie(query)
    except Exception:
        return []

    candidates = []
    for hit in hits:
        if len(candidates) >= _TMDB_DETAIL_MAX:
            break
        tmdb_id = hit.get("id")
        if not tmdb_id or tmdb_id in already_held:
            continue
        # No release date means sync_film will refuse it, so the row could
        # only ever fail when clicked — the same filter logger_search uses.
        if not (hit.get("release_date") or "").strip():
            continue
        already_held.add(tmdb_id)
        candidates.append(hit)

    shown = _features_only(candidates)[:room]
    directors = _tmdb_directors([h["id"] for h in shown])
    return [
        {
            "id": None,
            "tmdb_id": hit["id"],
            "title": hit.get("title") or hit.get("original_title") or "",
            "year": (hit.get("release_date") or "")[:4],
            "canon": False,
            # Not held, so it cannot have been logged.
            "seen": False,
            "director": directors.get(hit["id"], ""),
        }
        for hit in shown
    ]


@require_GET
def top_search(request):
    """JSON for the top bar's search: collections and films, from us and TMDB.

    Two halves in one list. The local half is a cached, viewer-free index of
    every collection and every film we hold (``catalog.canon_search``); the
    other is ONE TMDB title search, so a member can reach a film the canon has
    never carried. A TMDB hit we already hold is dropped — it is in the local
    half already, with a real film id — and the rest come back with a bare
    ``tmdb_id`` for the client to ingest on the way into the modal.

    Titles only, both halves. Every film says whether it is in the canon, so
    the answer to "do I get points for this" is in the list rather than behind
    a click.

    Signed-in only (the control is member chrome). A TMDB failure degrades to
    the local half alone rather than an error — the same contract
    ``logger_search`` keeps.
    """
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"ok": True, "collections": [], "films": []})

    collections, held = search_held(q)
    # The cached index is viewer-free on purpose (it is shared by everyone),
    # so whether THIS member has logged a hit is asked separately, once, of
    # the handful of ids the search actually returned. A film from the TMDB
    # half cannot be logged — we do not hold it — so it is never in here.
    seen = set(
        UserFilm.objects.filter(
            user=request.user, film_id__in=[f["i"] for f in held]
        ).values_list("film_id", flat=True)
    )
    films = [
        {
            "id": f["i"],
            "tmdb_id": f["x"],
            "title": f["t"],
            "year": f["y"],
            "canon": f["c"],
            "seen": f["i"] in seen,
            "director": f["d"],
        }
        for f in held
    ]
    already = {f["tmdb_id"] for f in films if f["tmdb_id"]}
    films.extend(_tmdb_half(q, already, _TOP_SEARCH_MAX - len(films)))

    return JsonResponse(
        {
            "ok": True,
            "collections": [
                {"name": c["n"], "slug": c["s"], "lens": c["l"]} for c in collections
            ],
            "films": films,
        }
    )


@require_POST
def logger_add_film(request):
    """Resolve one TMDB id into a Film and hand back the film-modal payload.

    The point of Single Film mode: a film the canon has never held is INGESTED
    here (``sync_film`` create-or-update, so a film we already hold keeps its
    pk and its ratings), and then opens in the standard modal where logging,
    rating and dating work exactly as they do anywhere else. Logging routes
    through the usual ``log_film`` endpoint, so a film that IS in the canon
    scores like any other and one that isn't writes its zero-delta ledger item.

    Signed-in only. ``sync_film`` refuses a film with no release date (our
    ingestion rule), which surfaces as a plain error rather than a 500.
    """
    try:
        tmdb_id = int(request.POST.get("tmdb_id", ""))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "bad_input"}, status=400)
    try:
        film, _created = sync_film(tmdb_id)
    except TMDBError:
        return JsonResponse({"ok": False, "error": "unresolvable"}, status=502)
    # The same builder the by-pk modal endpoint uses (points, collections, the
    # viewer's own rating and watch date) rather than a second copy that could
    # drift — see accounts.views.film_modal_payload_for.
    return JsonResponse(
        {"ok": True, "film": film_modal_payload_for(request.user, film)}
    )


def _collection_tiles(collection, user):
    """The /canon mosaic tile dicts for one collection's films (tiny poster + full
    film-modal payload), chronological — same shape DiscoverView builds for c.tiles.
    Seen state comes from the signed-in user's UserFilm rows."""
    from scoring.scoring import catalog_index

    idx = catalog_index()
    cent_map = idx["centrality"]
    value = idx["value"]
    if getattr(user, "is_authenticated", False):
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
