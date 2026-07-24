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


def get_canon_index():
    """The shared per-film value index, served from the cache and keyed by the
    current CanonVersion. Computed on a miss; reused by every score computation
    until an editorial/weights change bumps the version. Use this everywhere
    instead of ``catalog_index()`` unless you deliberately want a fresh compute."""
    version = CanonVersion.get().version
    key = f"canon_index:v{version}"
    idx = cache.get(key)
    if idx is None:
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
    mov, lst, spine, centrality = (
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
        if slug == "movements":
            mov[fid] += 1
        elif slug == "lists":
            lst[fid] += 1
            if is_spine:
                spine[fid] = True

    # Exclude campaign-orphaned films from the canon: they have no memberships,
    # are kept only to preserve ratings/PK, and must contribute 0 to every score
    # and count. Dropping them here cascades through ``value``, ``max_score``,
    # ``user_totals`` (film_points, seen_count, film_count) automatically.
    film_ids = set(
        Film.objects.filter(orphaned_via_campaign=False).values_list("id", flat=True)
    )
    value = {
        fid: w.base_z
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
    film_count = len(film_ids)
    seen_count = len(seen & film_ids)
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


def user_score(user):
    """(score_float, pct_int) — the live Cinephilia Score and its share of max."""
    t = user_totals(user)
    return t["score"], t["pct"]


# Fallback ladder if the "cinephilia_tiers" Setting is missing/empty.
_DEFAULT_TIER_LADDER = [
    (2, "Encyclopedic"),
    (10, "Devout"),
    (25, "Well-Versed"),
    (50, "Conversant"),
    (100, "Curious"),
]


def tier_ladder():
    """The Cinephilia Score tier ladder as ``[(top_percent, label), ...]`` sorted
    ascending, read from the ``cinephilia_tiers`` general Setting (one
    ``"PCT Label"`` per line — e.g. ``"25 Well-Versed"``). Editable in the
    siteadmin Settings console. Falls back to the default ladder if unset."""
    from ops.models import Setting

    rows = []
    for line in Setting.lines("cinephilia_tiers"):
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        pct_s, label = parts
        try:
            pct = int(pct_s)
        except ValueError:
            continue
        label = label.strip()
        if label:
            rows.append((pct, label))
    rows = rows or list(_DEFAULT_TIER_LADDER)
    rows.sort(key=lambda r: r[0])
    return rows


def percentile_and_tier(user, score=None):
    """Where a user stands among all members, read from the ``UserScore`` cache.

    Returns ``(top_pct, ahead_pct, tier_label)``:
      - ``ahead_pct`` — % of members with a strictly lower score ("ahead of Y%")
      - ``top_pct``   — 100 − ahead_pct ("Top X%"), floored at 1
      - ``tier_label``— the matching tier from ``tier_ladder()`` (most exclusive
                        tier whose cutoff still includes this user)

    Returns ``(None, None, None)`` when the cache is empty (nothing to rank
    against — run ``recompute_scores``). The caller passes the user's live
    ``score`` so the standing agrees with the score shown on the page.
    """
    from decimal import Decimal

    from .models import UserScore

    total = UserScore.objects.count()
    if total < 1:
        return None, None, None
    if score is None:
        score = user_score(user)[0]
    below = UserScore.objects.filter(total_score__lt=Decimal(str(score))).count()
    ahead_pct = round(100 * below / total)
    top_pct = max(1, 100 - ahead_pct)
    # exact "top fraction" (at-or-above / total) drives the tier cutoff match
    exact_top = 100.0 * (total - below) / total
    tier_label = next((label for pct, label in tier_ladder() if exact_top <= pct), None)
    return top_pct, ahead_pct, tier_label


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
        "film_count": len(idx["film_ids"]),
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
        "ordinary": fmt(w.base_z),
        "movement_spine": fmt(
            w.base_z + w.movement_weight + w.list_weight + w.spine_premium
        ),
        "two_lists_spine": fmt(w.base_z + w.list_weight * sqrt(2) + w.spine_premium),
        # completion bonuses at real collection sizes
        "docs_size": docs_size,
        "docs_bonus": fmt(w.completion_list * sqrt(docs_size)),
        "spine_size": spine_size,
        "spine_bonus": fmt(w.completion_spine * sqrt(spine_size)),
    }
