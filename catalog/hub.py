"""The data behind /canon/, the public hub: what CineBrats is, the canon's true
size, and every collection as a card that links to its own page.

Nothing here is about the viewer. Every figure is counted from the CANON (the
films that sit in at least one collection and have not been taken out of it),
never from every film we hold: members log thousands of films that are in no
collection, and counting those once put "5,975 films" on a canon of 1,109.

Collections sit in a fixed order and each card's still is chosen by rule, so
the canon reads the same on every visit. The one thing that changes is the
featured Watch Guides, drawn fresh on every load.
"""

import random
from collections import defaultdict

from django.urls import reverse

from .models import _TMDB_IMAGE_PATH, Collection, CollectionFilm, Film, WatchGuide
from .sorting import collection_sort_key

# Lists lead: they are the canon's backbone and hold the Greatest 250.
LENS_ORDER = ("lists", "movements", "auteurs")
FEATURED_GUIDES = 8

_IMAGES = "https://image.tmdb.org/t/p/"
# Every card is a third of the page wide, the featured row a quarter.
_LARGE = "w780"

# One line under each section's heading saying what that type of collection
# is. Plain on purpose: it defines, it does not sell. (HTML entities, rendered
# as they are.)
LENS_INTRO = {
    "lists": (
        "A List gathers films that share a distinction: a place on the great "
        "critics&rsquo; polls, a major award, or the best of one kind of film."
    ),
    "movements": (
        "A Movement is a group of films made in the same place and period that "
        "share a style or a set of ideas."
    ),
    "auteurs": (
        "An Auteur is a director with a style of their own. Each collection "
        "holds that director&rsquo;s essential films."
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


def _draw(pool, count):
    """``count`` of ``pool`` at random, a fresh draw on every call."""
    return random.sample(pool, min(count, len(pool)))


def _film_card(film, size=_LARGE):
    return {
        "title": film["title"],
        "year": film["year"] or "",
        "director": film["director"],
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
            "director": " & ".join(
                d.strip() for d in (director or "").split(",") if d.strip()
            ),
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
    size = _LARGE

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


def _featured_guides(films, spine_ids):
    """The featured Watch Guides: drawn from the Greatest 250 (any canon film,
    on a canon with no spine), from films that have a still to show and a
    guide written."""
    pool = [films[f] for f in (spine_ids or list(films)) if films[f]["path"]]
    pool.sort(key=lambda f: f["pk"])
    leads = {}
    for guide in WatchGuide.objects.filter(film_id__in=[f["pk"] for f in pool]):
        points = guide.points("case")
        if points:
            leads[guide.film_id] = points[0][0].replace("[[", "").replace("]]", "")
    written = [f for f in pool if f["pk"] in leads]
    return [
        {**_film_card(f), "lead": leads[f["pk"]]}
        for f in _draw(written, FEATURED_GUIDES)
    ]


# The foot of the page shows members' real scores, cycling. Enough of them to
# feel like a crowd; with fewer than this the page invents figures instead.
SCORES_SHOWN = 300
_MIN_REAL_SCORES = 5


def _member_scores():
    """Real Cinephilia Scores to cycle through at the foot of the page: every
    member above zero whose profile is public (a private profile's score is
    nobody else's to show), at most ``SCORES_SHOWN`` of them, in a fresh
    order. No name or anything else goes with a figure."""
    from scoring.models import UserScore

    scores = [
        round(float(s), 2)
        for s in UserScore.objects.filter(
            total_score__gt=0, user__profile_private=False
        ).values_list("total_score", flat=True)
    ]
    random.shuffle(scores)
    return scores[:SCORES_SHOWN]


def _score_panel(max_score):
    """The score the panel opens on, its share of the canon, and the figures
    the page cycles through."""
    from scoring.scoring import fmt_points

    scores = _member_scores()
    if len(scores) < _MIN_REAL_SCORES:
        scores = []
    first = scores[0] if scores else round(max_score * random.uniform(0.25, 0.4), 2)
    share = 100 * first / max_score if max_score else 0
    return {
        "hub_score_first": fmt_points(first),
        "hub_score_pct": f"{min(share, 100):.1f}",
        "hub_scores": {"scores": scores, "max": round(float(max_score), 2)},
    }


def hub_context():
    """Everything the hub template renders, as one dict."""
    from scoring.scoring import catalog_stats, get_canon_index

    idx = get_canon_index()
    stats = catalog_stats()
    films, years, directors = _canon_films(idx)
    by_lens, lens_names, spine_ids = _collections(films)
    sections = _sections(by_lens, lens_names, films, idx["value"])
    cards = [card for sec in sections for card in sec["cards"]]
    guides = _featured_guides(films, spine_ids)
    span, lo, hi = _span(years)
    score_panel = _score_panel(float(idx["max_score"]))
    return {
        **score_panel,
        "cards": cards,
        # The canon's size has ONE definition, catalog_stats(), shared with
        # the homepage, the sign-up wizard and the member page.
        "film_count": stats["film_count"],
        "collection_count": stats["collection_count"],
        "hub_numbers": {
            "films": stats["film_count"],
            "collections": stats["collection_count"],
            "directors": len(directors),
            # A plain hyphen here: in the numbers band's tight, heavy setting an
            # en dash runs into the digits on either side. The cards keep theirs.
            "span": span.replace("–", "-"),
        },
        "hub_sections": sections,
        "hub_guides": guides,
        # The decade filter's choices: every decade the canon touches.
        "hub_decades": list(range(lo // 10 * 10, hi + 1, 10)) if lo else [],
        "hub_search": [
            {"name": c["name"], "lens": c["lens_name"], "url": c["url"]} for c in cards
        ],
    }
