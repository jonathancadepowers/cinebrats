"""The local half of the top bar's search.

The search answers from two places at once — what we already hold, and TMDB —
so a member can find any film, not only the ones the canon happens to carry.
This module is the half we hold: one cached, viewer-free index of every
collection title and every film title in the database, which
``catalog.views.top_search`` filters and then merges with TMDB's hits.

It matches TITLES only. Searching a director used to be part of this and was
dropped: with TMDB in the same list, a director's name returns their whole
filmography from two sources at once, which buries the thing you typed.

A match resolves to a collection slug, a film id, or a bare TMDB id; the film
modal hydrates the rest, which is why the index can stay this thin.
"""

import unicodedata

from django.core.cache import cache

from scoring.models import CanonVersion

# Long, because CanonVersion already invalidates on any membership or
# collection change. The TTL only backstops the edits it does NOT bump —
# renaming a collection, or ingesting a film that joins no collection. The
# latter needs no urgency: a film we just pulled in from TMDB is still on
# TMDB, so the search finds it through the other half either way.
_TTL = 15 * 60


def norm(value):
    """Accent- and case-folded, for comparing a typed query against a title.

    The canon is full of Noé, Amélie and Kieślowski and nobody types the
    diacritics, so both sides of every compare come through here.
    """
    decomposed = unicodedata.normalize("NFD", value or "")
    stripped = "".join(c for c in decomposed if unicodedata.category(c) != "Mn")
    return stripped.lower()


def build_index():
    """Every collection, and every film we hold, flagged for canon membership.

    Films OUTSIDE the canon are indexed too — a member can log anything, and
    the result list says which side of the canon each film falls on rather
    than hiding the ones that earn no points. A film a campaign orphaned is
    out of the canon by the project's rule, so it is flagged, not dropped.
    """
    from catalog.models import Collection, Film

    collections = [
        {"n": c.name, "s": c.slug, "l": c.lens.singular if c.lens else ""}
        for c in Collection.objects.select_related("lens").order_by("name")
    ]
    canon_ids = set(
        Film.objects.filter(orphaned_via_campaign=False, memberships__isnull=False)
        .distinct()
        .values_list("id", flat=True)
    )
    films = [
        {
            "i": fid,
            "t": title,
            "y": released.year if released else "",
            # Carried so the view can tell a film we already hold from the
            # same film coming back out of TMDB, and show it once.
            "x": tmdb_id,
            "c": fid in canon_ids,
            # The director is on the row already; carrying it here saves the
            # view a second query, and the result rows show it to tell two
            # films of the same name apart.
            "d": director or "",
        }
        for fid, title, released, tmdb_id, director in Film.objects.order_by(
            "title"
        ).values_list("id", "title", "release_date", "tmdb_id", "director")
    ]
    return {"collections": collections, "films": films}


# The index's SHAPE, which CanonVersion knows nothing about — it tracks the
# canon's data, not the dict we store it in. The cache outlives a deploy, so a
# release that changes an entry's keys reads the previous release's index and
# KeyErrors on the new ones. Bump this whenever an entry gains, loses or
# renames a key. (Same trap as scoring.scoring._INDEX_KEYS; this index is
# small enough to version rather than shape-check.)
#   v3: film entries gained "d" (director).
_SHAPE = 3


def get_index():
    """The cached index. Keyed by CanonVersion, so an editorial change that
    moves the canon serves a fresh one on the next request — and by _SHAPE, so
    a release that changes the entries never reads the old ones."""
    key = f"canon_search:s{_SHAPE}:v{CanonVersion.get().version}"
    idx = cache.get(key)
    if not isinstance(idx, dict) or idx.keys() != {"collections", "films"}:
        idx = build_index()
        cache.set(key, idx, _TTL)
    return idx


def search(query, *, limit=8):
    """``(collections, films)`` whose titles contain ``query``.

    Films come back canon-first, then by where the match falls in the title —
    so typing "blue" offers *Blue Velvet* before *Betty Blue* — and only then
    alphabetically.
    """
    idx = get_index()
    q = norm(query)
    if not q:
        return [], []
    collections = [c for c in idx["collections"] if q in norm(c["n"])][:limit]
    films = [f for f in idx["films"] if q in norm(f["t"])]
    films.sort(key=lambda f: (not f["c"], norm(f["t"]).find(q), norm(f["t"])))
    return collections, films[:limit]
