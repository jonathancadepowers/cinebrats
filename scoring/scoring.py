"""Cinephilia Score — the scoring engine (single source of truth).

A user's score estimates how much of the essential film canon they've seen,
weighting films by importance (lens-differentiated membership, with diminishing
returns) and rewarding collection completion:

    value(f) = Z + X·√(movement memberships) + Y·√(list memberships)
                 + S·(on the spine list?)        (auteur memberships add 0)

    SCORE = Σ value(f)              over films the user has seen
          + Σ β_lens·√(size)        over collections fully completed

The weights live in ``ScoringWeightsVersion`` (dated, immutable snapshots;
editable in the admin console, where a change inserts a new version) — this
module reads the *current* version live, so the score re-tunes the moment a new
version lands. Only the formula's *shape* is fixed here.
"""

from collections import defaultdict
from math import sqrt
from types import SimpleNamespace

from django.core.cache import cache

from catalog.models import Collection, CollectionFilm, Film

from .models import CanonVersion, ScoringWeightsVersion

# The shared per-film value index is identical for every user and changes only on
# editorial/weights changes, so it's cached (in the cache backend) keyed by
# CanonVersion.version. A version bump invalidates it. TTL is only a cleanup
# safety net — correctness comes from the version key, not expiry.
_CANON_INDEX_TTL = 60 * 60 * 12  # 12h

_WEIGHT_FIELDS = (
    "base_z",
    "auteur_weight",
    "movement_weight",
    "list_weight",
    "spine_premium",
    "completion_auteur",
    "completion_movement",
    "completion_list",
    "completion_spine",
)


def _completion_weight(w, lens_slug, is_spine):
    if is_spine:
        return w.completion_spine
    return {
        "lists": w.completion_list,
        "movements": w.completion_movement,
        "auteurs": w.completion_auteur,
    }.get(lens_slug, 0.0)


# Every key ``catalog_index()`` returns. The cache key is versioned by
# CanonVersion, which tracks DATA changes — it says nothing about the SHAPE of
# the dict, so a release that adds a key would otherwise read a dict cached by
# the previous release and KeyError on it (this took /guide down once, because
# the cache is shared in the database and survives a deploy). A cached entry
# whose keys don't match this set is from another release: treat it as a miss.
# Keep in sync with catalog_index(); scoring/tests.py asserts that they match.
_INDEX_KEYS = frozenset(
    {
        "weights",
        "value",
        "centrality",
        "film_ids",
        "canon_film_ids",
        "coll_size",
        "coll_lens",
        "coll_spine",
        "coll_films",
        "max_score",
    }
)


def get_canon_index():
    """The shared per-film value index, served from the cache and keyed by the
    current CanonVersion. Computed on a miss; reused by every score computation
    until an editorial/weights change bumps the version. Use this everywhere
    instead of ``catalog_index()`` unless you deliberately want a fresh compute."""
    version = CanonVersion.get().version
    key = f"canon_index:v{version}"
    idx = cache.get(key)
    if not isinstance(idx, dict) or idx.keys() != _INDEX_KEYS:
        idx = catalog_index()
        cache.set(key, idx, _CANON_INDEX_TTL)
    return idx


def bump_canon_version():
    """Invalidate the cached canon index (call after any editorial/weights change
    that alters film values). Returns the new version."""
    return CanonVersion.bump()


def catalog_index():
    """Precompute everything the score needs from the live catalog in a couple of
    queries: each film's point value, each collection's facts, and the ceiling.
    Carries a plain (cacheable) ``weights`` snapshot so downstream helpers stay
    consistent. This is the *uncached* compute — prefer ``get_canon_index()``."""
    wv = ScoringWeightsVersion.current()
    # A picklable snapshot (not the model instance) so the whole index caches
    # cleanly; attribute access (w.base_z, w.completion_spine, …) is preserved.
    w = SimpleNamespace(**{f: getattr(wv, f) for f in _WEIGHT_FIELDS}, version_id=wv.pk)
    rows = CollectionFilm.objects.values_list(
        "film_id",
        "collection_id",
        "collection__lens__slug",
        "collection__is_spine",
    )
    aut, mov, lst, spine, centrality = (
        defaultdict(int),
        defaultdict(int),
        defaultdict(int),
        defaultdict(bool),
        defaultdict(int),
    )
    coll_size, coll_lens, coll_spine, coll_films = (
        defaultdict(int),
        {},
        {},
        defaultdict(set),
    )
    for fid, cid, slug, is_spine in rows:
        centrality[fid] += 1
        coll_size[cid] += 1
        coll_lens[cid] = slug
        coll_spine[cid] = is_spine
        coll_films[cid].add(fid)
        if slug == "auteurs":
            aut[fid] += 1
        elif slug == "movements":
            mov[fid] += 1
        elif slug == "lists":
            lst[fid] += 1
            if is_spine:
                spine[fid] = True

    # Exclude campaign-orphaned films from scoring: they have no memberships,
    # are kept only to preserve ratings/PK, and must contribute 0 to every score
    # and count. Dropping them here cascades through ``value``, ``max_score``,
    # ``user_totals`` (film_points, seen_count, film_count) automatically.
    #
    # NOTE this is deliberately broader than "the canon": an *unflagged* orphan
    # (zero memberships, e.g. left behind by an admin ``delete_collection`` or a
    # membership removed without the campaign flag) still belongs in here so it
    # keeps contributing ``base_z`` until someone notices via the orphan-integrity
    # alert and resolves it — see the "no orphans" rule in CLAUDE.md. Anything
    # that actually needs "is this film in the canon" (e.g. the profile's
    # "Canon Films Seen" stat) must use ``canon_film_ids`` below instead, which
    # is scoped strictly to real Collection membership.
    film_ids = set(
        Film.objects.filter(orphaned_via_campaign=False).values_list("id", flat=True)
    )
    canon_film_ids = set(centrality) & film_ids
    value = {
        fid: w.base_z
        + w.auteur_weight * sqrt(aut[fid])
        + w.movement_weight * sqrt(mov[fid])
        + w.list_weight * sqrt(lst[fid])
        + (w.spine_premium if spine[fid] else 0.0)
        for fid in film_ids
    }
    max_score = sum(value.values()) + sum(
        _completion_weight(w, coll_lens[cid], coll_spine[cid]) * sqrt(coll_size[cid])
        for cid in coll_size
    )
    return {
        "weights": w,
        "value": value,
        "centrality": centrality,
        "film_ids": film_ids,
        "canon_film_ids": canon_film_ids,
        "coll_size": coll_size,
        "coll_lens": coll_lens,
        "coll_spine": coll_spine,
        "coll_films": coll_films,
        "max_score": max_score,
    }


def _seen_ids(user):
    from accounts.models import UserFilm

    return set(UserFilm.objects.filter(user=user).values_list("film_id", flat=True))


def user_totals(user, idx=None, seen=None):
    """A user's full standing, computed live. ``score`` and ``points_left`` are
    floats; the caller formats to 2 decimals for display."""
    idx = idx if idx is not None else get_canon_index()
    seen = seen if seen is not None else _seen_ids(user)
    w, value, film_ids = idx["weights"], idx["value"], idx["film_ids"]

    film_points = sum(value[fid] for fid in seen if fid in film_ids)
    completion_points = 0.0
    completed = 0
    for cid, size in idx["coll_size"].items():
        if size and idx["coll_films"][cid] <= seen:  # every real film seen
            completion_points += _completion_weight(
                w, idx["coll_lens"][cid], idx["coll_spine"][cid]
            ) * sqrt(size)
            completed += 1

    total = film_points + completion_points
    max_score = idx["max_score"]
    # "film_count"/"seen_count" describe canon coverage (what % of the canon
    # have you seen) — scoped to real Collection membership, not the broader
    # scoring-only ``film_ids`` (which also carries unflagged orphans).
    canon_film_ids = idx["canon_film_ids"]
    film_count = len(canon_film_ids)
    seen_count = len(seen & canon_film_ids)
    return {
        "score": total,
        "film_points": film_points,
        "completion_points": completion_points,
        "collections_completed": completed,
        "max_score": max_score,
        "pct": round(100 * total / max_score) if max_score else 0,
        "film_count": film_count,
        "seen_count": seen_count,
        "not_seen": film_count - seen_count,
        "points_left": max_score - total,
    }


def collection_worth(idx, cid):
    """What a collection is worth in full: the value of all its films plus its
    completion bonus (i.e. what finishing it from zero would earn)."""
    w = idx["weights"]
    films = idx["coll_films"].get(cid, set())
    if not films:
        return 0.0
    fp = sum(idx["value"].get(fid, w.base_z) for fid in films)
    cb = _completion_weight(
        w, idx["coll_lens"].get(cid, ""), idx["coll_spine"].get(cid, False)
    ) * sqrt(len(films))
    return fp + cb


def points_to_finish(idx, cid, seen):
    """Points the user would gain by finishing a collection from where they are:
    the value of the films they haven't seen, plus the completion bonus they'd
    unlock. Zero if already complete."""
    w = idx["weights"]
    films = idx["coll_films"].get(cid, set())
    unseen = films - seen
    if not unseen:
        return 0.0
    gain = sum(idx["value"].get(fid, w.base_z) for fid in unseen)
    gain += _completion_weight(
        w, idx["coll_lens"].get(cid, ""), idx["coll_spine"].get(cid, False)
    ) * sqrt(len(films))
    return gain


def guest_scoring_payload(idx=None):
    """Compact scoring data for guest mode so a logged-out visitor's browser can
    compute the exact Cinephilia Score locally as they rate films: per-film point
    value, each Collection's completion bonus + film ids, and the max-score
    ceiling. Ids are strings (to match localStorage keys). Not user-specific."""
    idx = idx if idx is not None else get_canon_index()
    w = idx["weights"]
    collections = []
    for cid, films in idx["coll_films"].items():
        size = idx["coll_size"].get(cid, 0)
        if not size:
            continue
        bonus = _completion_weight(
            w, idx["coll_lens"].get(cid, ""), idx["coll_spine"].get(cid, False)
        ) * sqrt(size)
        collections.append({"bonus": bonus, "films": sorted(str(f) for f in films)})
    return {
        "films": {str(fid): v for fid, v in idx["value"].items()},
        "collections": collections,
        "max": idx["max_score"],
    }


def simulator_data(user, idx=None, seen=None):
    """Read-only "what-if" figures for the Scoring Simulator (/settings). Nothing
    here is persisted — it's purely a calculator the user plays with:

    - ``current_score`` / ``max_score`` / ``current_pct`` — where they stand now.
    - ``avg_film_value`` — the mean value of a CANON film, used to estimate "how
      many films to reach a target" (a linear estimate that deliberately ignores
      completion bonuses — the caller notes this). Averaged over
      ``canon_film_ids``, NOT over ``value``: the latter carries every scored
      film, including the ~1,600 in no collection that are worth 0.00, which
      dragged the mean down to a third of the truth and inflated every estimate
      by the same factor.
    - ``films_unseen`` — canon films this user hasn't seen. The estimates cap at
      it: no target can need more films than are left to watch, and without the
      cap "100% of the canon" asked for more films than the canon contains.
    - ``collections`` — every Collection with films, each carrying the exact score
      ``gain`` from finishing it (``points_to_finish``: unseen-film values + the
      completion bonus) so the UI can show a precise per-Collection delta.
    """
    idx = idx if idx is not None else get_canon_index()
    seen = seen if seen is not None else _seen_ids(user)
    t = user_totals(user, idx, seen)
    value = idx["value"]
    canon_ids = idx["canon_film_ids"]
    n = len(canon_ids)
    avg = (sum(value.get(fid, 0.0) for fid in canon_ids) / n) if n else 0.0

    names = {
        c["id"]: c
        for c in Collection.objects.select_related("lens").values(
            "id", "name", "lens__name"
        )
    }
    colls = []
    for cid, size in idx["coll_size"].items():
        meta = names.get(cid)
        if not meta or not size:
            continue
        unseen = len(idx["coll_films"].get(cid, set()) - seen)
        colls.append(
            {
                "id": cid,
                "name": meta["name"],
                "lens": meta["lens__name"] or "",
                "gain": points_to_finish(idx, cid, seen),
                "unseen": unseen,
                "complete": unseen == 0,
            }
        )
    # sorted by lens then name so {% regroup %} groups cleanly into <optgroup>s
    colls.sort(key=lambda c: (c["lens"], c["name"].lower()))
    return {
        "current_score": t["score"],
        "max_score": t["max_score"],
        "current_pct": t["pct"],
        "avg_film_value": avg,
        "seen_count": t["seen_count"],
        "film_count": t["film_count"],
        "films_unseen": max(t["film_count"] - t["seen_count"], 0),
        "collections": colls,
    }


def goal_progress(user, seen=None):
    """Percent of films across the user's goal Collections they've seen ("—" when
    no goals). Real memberships only."""
    from accounts.models import Goal

    seen = seen if seen is not None else _seen_ids(user)
    goal_col_ids = set(
        Goal.objects.filter(user=user).values_list("collection_id", flat=True)
    )
    if not goal_col_ids:
        return "—"
    goal_film_ids = set(
        CollectionFilm.objects.filter(collection_id__in=goal_col_ids).values_list(
            "film_id", flat=True
        )
    )
    if not goal_film_ids:
        return "0%"
    return f"{round(100 * len(goal_film_ids & seen) / len(goal_film_ids))}%"


def fmt_points(x):
    """The one canonical way to render a points/score figure for display: always
    two decimal places, with a thousands separator every three digits
    (e.g. ``1,097.06``, ``96.00``). Presentation-only — computation keeps full
    precision. Route every user-visible points/score string through this."""
    return f"{float(x):,.2f}"


def canon_standing(seen, idx=None):
    """Where a set of seen films stands against the canon, shaped for display:
    canon films seen (of how many), the Cinephilia Score (of the max), and the
    Collections fully completed, named. The same ``user_totals`` arithmetic the
    profile uses, plus the completed list — for any ``seen`` set, so it serves
    a member (``user_standing``) and a guest's stashed Letterboxd history
    (``accounts.letterboxd.projected_score``) identically."""
    idx = idx if idx is not None else get_canon_index()
    seen = set(seen)
    t = user_totals(None, idx=idx, seen=seen)
    done_ids = [
        cid
        for cid, size in idx["coll_size"].items()
        if size and idx["coll_films"][cid] <= seen
    ]
    completed = [
        {"name": name, "lens": lens}
        for name, lens in Collection.objects.filter(id__in=done_ids)
        .order_by("lens__name", "name")
        .values_list("name", "lens__name")
    ]
    return {
        "seen": t["seen_count"],
        "canon_total": t["film_count"],
        "score": fmt_points(t["score"]),
        "max_score": fmt_points(t["max_score"]),
        "pct": t["pct"],
        "completed": completed,
        "collections_total": len(idx["coll_size"]),
    }


def user_standing(user):
    """``canon_standing`` for a member's real logs."""
    return canon_standing(_seen_ids(user))


def user_score(user):
    """(score_float, pct_int) — the live Cinephilia Score and its share of max."""
    t = user_totals(user)
    return t["score"], t["pct"]


def user_numbers(user):
    """The live "My Numbers vs. Canon" payload the log endpoint pushes to the
    page — same figures Discover renders on a fresh load, pre-formatted."""
    idx = get_canon_index()
    seen = _seen_ids(user)
    t = user_totals(user, idx, seen)
    return {
        "score": fmt_points(t["score"]),
        "pct": t["pct"],
        "seen_count": t["seen_count"],
        "not_seen": t["not_seen"],
        "collections_completed": t["collections_completed"],
        "points_left": fmt_points(t["points_left"]),
        "goal_progress": goal_progress(user, seen),
    }


def catalog_stats():
    """The current catalog ceiling and the figures behind it (for the FAQ)."""
    idx = get_canon_index()
    return {
        "max_score": idx["max_score"],
        "film_count": len(idx["canon_film_ids"]),
        "collection_count": Collection.objects.count(),
    }


def example_values():
    """Illustrative figures for the FAQ's worked examples, computed live from the
    current weights so the numbers never go stale. Per-film values use synthetic
    membership shapes (so they don't depend on any one film existing); completion
    bonuses use the real spine/themed-list sizes where present."""
    w = ScoringWeightsVersion.current()

    def fmt(x):
        return fmt_points(x)

    def size(c):
        return c.memberships.count() if c else 0

    docs = (
        Collection.objects.filter(lens__slug="lists", is_spine=False)
        .order_by("id")
        .first()
    )
    spine_col = Collection.objects.filter(is_spine=True).first()
    docs_size = size(docs) or 25
    spine_size = size(spine_col) or 100

    return {
        # per-film values (synthetic shapes matching the named example films)
        "ordinary": fmt(w.base_z + w.auteur_weight),
        "movement_spine": fmt(
            w.base_z
            + w.auteur_weight
            + w.movement_weight
            + w.list_weight
            + w.spine_premium
        ),
        "two_lists_spine": fmt(w.base_z + w.list_weight * sqrt(2) + w.spine_premium),
        # completion bonuses at real collection sizes
        "docs_size": docs_size,
        "docs_bonus": fmt(w.completion_list * sqrt(docs_size)),
        "spine_size": spine_size,
        "spine_bonus": fmt(w.completion_spine * sqrt(spine_size)),
    }
