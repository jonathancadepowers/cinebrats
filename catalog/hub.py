"""The data behind /canon/, the public hub: what CineBrats is, the canon's true
size, and every collection as a card that links to its own page.

Nothing here is about the viewer. Every figure is counted from the CANON (the
films that sit in at least one collection and have not been taken out of it),
never from every film we hold: members log thousands of films that are in no
collection, and counting those once put "5,975 films" on a canon of 1,109.

The page is the same on every load within a day. Collections sit in a fixed
order, each card's still is chosen by rule, and the two rotating rows (the
hero's stills and the featured Watch Guides) are drawn with the DATE as their
seed, so a visitor who comes back, and a search engine that reads the page
twice, find the same page until tomorrow.
"""

import random
from collections import defaultdict

from django.urls import reverse
from django.utils import timezone

from .models import _TMDB_IMAGE_PATH, Collection, CollectionFilm, Film, WatchGuide
from .sorting import collection_sort_key

# Lists lead: they are the canon's backbone and hold the Greatest 250.
LENS_ORDER = ("lists", "movements", "auteurs")
HERO_STILLS = 5
FEATURED_GUIDES = 8

_IMAGES = "https://image.tmdb.org/t/p/"
# A card in the dense Auteurs grid is about a quarter of the page wide; the
# other grids' cards, the hero and the featured row are larger.
_SMALL, _LARGE = "w300", "w780"

# One line under each section's heading, in the site's editorial voice.
LENS_INTRO = {
    "lists": (
        "The canon’s backbone: the films that critics, filmmakers and juries "
        "keep coming back to."
    ),
    "movements": (
        "Films that broke the rules together. Pick a movement and watch it whole."
    ),
    "auteurs": (
        "Directors whose films could be no one else’s, each in their essential works."
    ),
}


def _first_still(backdrops):
    """The best usable still's TMDB path, or "". A path is "/<name>.<ext>" and
    nothing else: the stored JSON is hand-editable and this becomes an image
    address."""
    for path in backdrops if isinstance(backdrops, list) else []:
        if isinstance(path, str) and _TMDB_IMAGE_PATH.match(path):
            return path
    return ""


def _span(years):
    if not years:
        return "", None, None
    lo, hi = min(years), max(years)
    return (str(lo) if lo == hi else f"{lo}–{hi}"), lo, hi


def _todays(name, pool, count):
    """``count`` of ``pool``, the same ones all day and different tomorrow."""
    rng = random.Random(f"{name}:{timezone.now().date().isoformat()}")
    return rng.sample(pool, min(count, len(pool)))


def _film_card(film, size=_LARGE):
    return {
        "title": film["title"],
        "year": film["year"] or "",
        "url": reverse("watch_guide_page", args=[film["tmdb_id"]]),
        "still": f"{_IMAGES}{size}{film['path']}",
    }


def _canon_films(idx):
    """Every canon film once, keyed by pk — what the numbers, the stills and
    the links need — with the years and the directors they add up to."""
    films, years, directors = {}, [], set()
    for pk, tmdb_id, title, released, director, backdrops in Film.objects.filter(
        pk__in=idx["canon_film_ids"]
    ).values_list("pk", "tmdb_id", "title", "release_date", "director", "backdrops"):
        year = released.year if released else None
        films[pk] = {
            "pk": pk,
            "tmdb_id": tmdb_id,
            "title": title,
            "year": year,
            "path": _first_still(backdrops),
        }
        if year:
            years.append(year)
        directors.update(d.strip() for d in (director or "").split(",") if d.strip())
    return films, years, directors


def _collections(films):
    """Every collection as a card, grouped by its Lens's slug, with each
    Lens's name and the Greatest 250's films."""
    members = defaultdict(list)
    for cid, fid in CollectionFilm.objects.filter(film_id__in=films).values_list(
        "collection_id", "film_id"
    ):
        members[cid].append(fid)

    by_lens, lens_names, spine_ids = defaultdict(list), {}, []
    for c in Collection.objects.select_related("lens"):
        fids = members.get(c.pk, [])
        span, lo, hi = _span([films[f]["year"] for f in fids if films[f]["year"]])
        lens_names[c.lens.slug] = c.lens.name
        by_lens[c.lens.slug].append(
            {
                "name": c.name,
                "slug": c.slug,
                "lens": c.lens.slug,
                "lens_name": c.lens.singular,
                "films": len(fids),
                "span": span,
                "year_lo": lo or "",
                "year_hi": hi or "",
                "is_spine": c.is_spine,
                "url": reverse("collection_page", args=[c.slug]),
                "_fids": fids,
            }
        )
        if c.is_spine:
            spine_ids = fids
    return by_lens, lens_names, spine_ids


def _card_order(card):
    """The spine leads its section; the rest follow by name (a person by
    surname, a title with its leading article set aside)."""
    return (not card["is_spine"], collection_sort_key(card["name"], card["lens"]))


def _give_stills(group, films, values, used):
    """Give each card in ``group`` a still: its most valuable film's, passing
    over a film whose still an earlier card already shows — a film in four
    lists would otherwise put the same picture on four cards."""
    size = _SMALL if group and group[0]["lens"] == "auteurs" else _LARGE

    def rank(pk):
        return (-values.get(pk, 0), films[pk]["year"] or 0, pk)

    for card in group:
        ranked = sorted((f for f in card.pop("_fids") if films[f]["path"]), key=rank)
        fresh = [f for f in ranked if f not in used]
        pick = (fresh or ranked or [None])[0]
        card["still"] = f"{_IMAGES}{size}{films[pick]['path']}" if pick else ""
        if pick:
            used.add(pick)


def _sections(by_lens, lens_names, films, values):
    """The Lenses in display order, each with its cards in a fixed order."""
    lenses = [s for s in LENS_ORDER if by_lens.get(s)] + sorted(
        s for s in by_lens if s not in LENS_ORDER
    )
    sections, used = [], set()
    for slug in lenses:
        group = sorted(by_lens[slug], key=_card_order)
        _give_stills(group, films, values, used)
        sections.append(
            {
                "slug": slug,
                "label": lens_names[slug],
                "intro": LENS_INTRO.get(slug, ""),
                "cards": group,
                "count": len(group),
            }
        )
    return sections


def _rotating_rows(films, spine_ids):
    """The hero's stills and the featured Watch Guides. Both draw from the
    Greatest 250 (any canon film, on a canon with no spine), from films that
    have a still to show, and never show the same film twice between them."""
    pool = [films[f] for f in (spine_ids or list(films)) if films[f]["path"]]
    pool.sort(key=lambda f: f["pk"])
    hero = _todays("hub-hero", pool, HERO_STILLS)
    # The wall is laid out for exactly five. A canon too small to fill it
    # shows one still, not a wall with holes in it.
    if len(hero) < HERO_STILLS:
        hero = hero[:1]
    shown = {f["pk"] for f in hero}

    leads = {}
    for guide in WatchGuide.objects.filter(film_id__in=[f["pk"] for f in pool]):
        points = guide.points("case")
        if points:
            leads[guide.film_id] = points[0][0].replace("[[", "").replace("]]", "")
    written = [f for f in pool if f["pk"] in leads and f["pk"] not in shown]
    guides = [
        {**_film_card(f), "lead": leads[f["pk"]]}
        for f in _todays("hub-guides", written, FEATURED_GUIDES)
    ]
    return [_film_card(f) for f in hero], guides


def hub_context():
    """Everything the hub template renders, as one dict."""
    from scoring.scoring import get_canon_index

    idx = get_canon_index()
    films, years, directors = _canon_films(idx)
    by_lens, lens_names, spine_ids = _collections(films)
    sections = _sections(by_lens, lens_names, films, idx["value"])
    cards = [card for sec in sections for card in sec["cards"]]
    hero, guides = _rotating_rows(films, spine_ids)
    span, lo, hi = _span(years)
    return {
        "cards": cards,
        "film_count": len(films),
        "collection_count": len(cards),
        "hub_numbers": {
            "films": len(films),
            "collections": len(cards),
            "directors": len(directors),
            "span": span,
        },
        "hub_sections": sections,
        "hub_hero": hero,
        "hub_guides": guides,
        # The decade filter's choices: every decade the canon touches.
        "hub_decades": list(range(lo // 10 * 10, hi + 1, 10)) if lo else [],
        "hub_search": [
            {"name": c["name"], "lens": c["lens_name"], "url": c["url"]} for c in cards
        ],
    }
