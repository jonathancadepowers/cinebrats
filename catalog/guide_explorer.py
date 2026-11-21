"""The data behind the member page's Watch Guides explorer: every canon film
that has a guide, in order of release, with what the explorer's card shows.

Two halves. The films are the same for every viewer, so they are built once
and cached until the canon or a guide changes. What a member has SEEN is
theirs alone and is laid over the cached list per request, as positions in it.
"""

from django.core.cache import cache
from django.db.models import Count, Max

from .models import _TMDB_IMAGE_PATH, Film, WatchGuide

_STILL = "https://image.tmdb.org/t/p/w780"
# One letter per Lens a film belongs to, so the explorer can filter by Lens.
_LENS_LETTER = {"movements": "m", "auteurs": "a", "lists": "l"}
_CACHE_SECONDS = 60 * 60 * 24


def _plain(text):
    from catalog.templatetags.watch_guide import wiki_plain

    return str(wiki_plain(text))


def _still(backdrops):
    for path in backdrops if isinstance(backdrops, list) else []:
        if isinstance(path, str) and _TMDB_IMAGE_PATH.match(path):
            return f"{_STILL}{path}"
    return ""


def _directors(raw):
    return " & ".join(d.strip() for d in (raw or "").split(",") if d.strip())


def _collection_names(idx):
    """The card's "In N collections" names them in a tooltip. Names are sent
    once, in name order, and each film carries indexes into that list."""
    from .models import Collection

    names = dict(
        Collection.objects.filter(pk__in=idx["coll_films"]).values_list("pk", "name")
    )
    colls = sorted(set(names.values()), key=str.casefold)
    at = {name: i for i, name in enumerate(colls)}
    in_colls = {}
    for cid, fids in idx["coll_films"].items():
        if cid in names:
            for fid in fids:
                in_colls.setdefault(fid, []).append(at[names[cid]])
    return colls, in_colls


def _build(idx):
    """Every guided canon film as the explorer's card needs it, and the pk
    of each in the same order (kept server-side, to lay the seen films over)."""
    from scoring.scoring import fmt_points

    lenses = {}
    for cid, fids in idx["coll_films"].items():
        letter = _LENS_LETTER.get(idx["coll_lens"][cid], "")
        for fid in fids:
            lenses.setdefault(fid, set()).add(letter)

    colls, in_colls = _collection_names(idx)

    leads = {}
    for film_id, case in WatchGuide.objects.filter(
        film_id__in=idx["canon_film_ids"]
    ).values_list("film_id", "case"):
        points = (
            [p for p in case if isinstance(p, dict) and p.get("lead")]
            if isinstance(case, list)
            else []
        )
        if points:
            leads[film_id] = _plain(points[0]["lead"])

    rows = Film.objects.filter(pk__in=leads, release_date__isnull=False).values_list(
        "pk", "tmdb_id", "title", "release_date", "director", "backdrops"
    )
    films = []
    for pk, tmdb_id, title, released, director, backdrops in rows:
        films.append(
            (
                (released.year, -idx["value"].get(pk, 0), title.lower(), pk),
                pk,
                {
                    "id": tmdb_id,
                    "t": title,
                    "y": released.year,
                    "d": _directors(director),
                    "l": "".join(sorted(lenses.get(pk, set()) - {""}, key="mal".index)),
                    "n": idx["centrality"].get(pk, 0),
                    "v": fmt_points(idx["value"].get(pk, 0)),
                    "s": _still(backdrops),
                    "c": leads[pk],
                    "k": sorted(set(in_colls.get(pk, []))),
                },
            )
        )
    films.sort(key=lambda f: f[0])
    return [f[1] for f in films], [f[2] for f in films], colls


def _films():
    """The cached, viewer-free half: (pks, films, collection names). Keyed by
    the payload's shape (bump the ``v`` when an entry gains or loses a key: the
    cache survives a deploy) and by the canon's
    version and by the guides' count and latest edit, so a new or rewritten
    guide shows up at once."""
    from scoring.models import CanonVersion
    from scoring.scoring import get_canon_index

    stamp = WatchGuide.objects.aggregate(n=Count("pk"), at=Max("updated_at"))
    at = stamp["at"].timestamp() if stamp["at"] else 0
    key = f"guide_explorer:v2:{CanonVersion.get().version}:{stamp['n']}:{at}"
    hit = cache.get(key)
    if hit is None:
        hit = _build(get_canon_index())
        cache.set(key, hit, _CACHE_SECONDS)
    return hit


def explorer_payload(seen_ids):
    """The explorer's JSON: every guided canon film in release order, and the
    positions in that list of the films in ``seen_ids``."""
    pks, films, colls = _films()
    return {
        "films": films,
        "colls": colls,
        "seen": [i for i, pk in enumerate(pks) if pk in seen_ids],
    }


def guide_box(seen_ids):
    """The fifth Canon box's figures: how many guides, and the share of them
    this member has seen."""
    pks = _films()[0]
    seen = sum(1 for pk in pks if pk in seen_ids)
    return {"count": len(pks), "pct": round(100 * seen / len(pks)) if pks else 0}
