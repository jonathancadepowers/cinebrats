"""Score computations.

The full per-user recompute (the ``user_scores`` cache) is still to come; for
now this exposes the catalog-wide *maximum* Cinephilia Score, used to show the
current ceiling (and the "% of max") on the FAQ. It is derived entirely from the
live catalog, so it rises automatically as Collections are added.
"""

from math import sqrt

from django.db.models import Count, Q

from catalog.models import Collection, Film


def _film_centralities():
    """Each film's centrality = number of real (non-honorable-mention)
    Collection memberships it has."""
    return (
        Film.objects.annotate(
            centrality=Count(
                "memberships", filter=Q(memberships__is_honorable_mention=False)
            )
        ).values_list("centrality", flat=True)
    )


def user_score(user):
    """A user's live Cinephilia Score — film points (sqrt of each seen film's
    centrality) — and its share of the current catalog maximum. Derived on the
    fly from the live tables. Returns ``(score_float, pct_int)``.
    """
    score = sum(
        sqrt(k)
        for k in Film.objects.filter(seen_by__user=user)
        .annotate(
            k=Count("memberships", filter=Q(memberships__is_honorable_mention=False))
        )
        .values_list("k", flat=True)
        if k > 0
    )
    ceiling = catalog_stats()["max_score"]
    return score, (round(100 * score / ceiling) if ceiling else 0)


def goal_progress(user):
    """Percent of films (across the user's goal Collections) they've seen, as a
    display string. "—" when no goals are set. Used to live-update the stat when
    a goal is added/removed."""
    from accounts.models import Goal, UserFilm
    from catalog.models import CollectionFilm

    goal_col_ids = set(Goal.objects.filter(user=user).values_list("collection_id", flat=True))
    if not goal_col_ids:
        return "—"
    goal_film_ids = set(
        CollectionFilm.objects.filter(
            collection_id__in=goal_col_ids, is_honorable_mention=False
        ).values_list("film_id", flat=True)
    )
    if not goal_film_ids:
        return "0%"
    seen_ids = set(UserFilm.objects.filter(user=user).values_list("film_id", flat=True))
    return f"{round(100 * len(goal_film_ids & seen_ids) / len(goal_film_ids))}%"


def user_numbers(user):
    """The user's live "My Numbers vs. Canon" figures + Cinephilia Score,
    recomputed from the live tables. Mirrors ``DiscoverView`` exactly so the log
    endpoint can push the same values the page would render on a fresh load.
    """
    from accounts.models import Goal, UserFilm
    from catalog.models import CollectionFilm

    cent_rows = list(
        Film.objects.annotate(
            k=Count("memberships", filter=Q(memberships__is_honorable_mention=False))
        ).filter(k__gt=0).values_list("id", "k")
    )
    film_count = len(cent_rows)
    max_score = sum(sqrt(k) for _, k in cent_rows)
    seen_ids = set(UserFilm.objects.filter(user=user).values_list("film_id", flat=True))
    seen_count = 0
    seen_score = 0.0
    for fid, k in cent_rows:
        if fid in seen_ids:
            seen_count += 1
            seen_score += sqrt(k)

    goal_col_ids = set(Goal.objects.filter(user=user).values_list("collection_id", flat=True))
    goal_progress = "—"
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
    return {
        "score": f"{seen_score:.2f}",
        "pct": round(100 * seen_score / max_score) if max_score else 0,
        "seen_count": seen_count,
        "not_seen": film_count - seen_count,
        "points_left": f"{max_score - seen_score:.2f}",
        "goal_progress": goal_progress,
    }


def catalog_stats():
    """Return the current catalog ceiling and the figures it's derived from.

    ``max_score`` is the film-points maximum: the sum of sqrt(centrality) over
    every film — i.e. what a user who had seen everything would earn from films
    alone. (Completion bonuses sit on top; their constants are not yet fixed.)
    """
    cents = [c for c in _film_centralities() if c > 0]
    return {
        "max_score": sum(sqrt(c) for c in cents),
        "film_count": len(cents),
        "collection_count": Collection.objects.count(),
    }
