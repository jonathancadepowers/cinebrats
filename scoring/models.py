from django.conf import settings
from django.db import models


class UserScore(models.Model):
    """Cached CineBrats score for a user (1:1 with the user).

    This is a cache, not the source of truth — the score is fully derivable
    from user_films + collection_films + collections. It exists so the
    leaderboard (and the profile, for consistency) can read scores cheaply
    instead of recomputing across all users.

    Kept current app-level (no DB triggers): synchronously recomputed for one
    user when they log/unlog a film; recomputed in a background job for affected
    users on editorial collection_films changes; and fully rebuildable from the
    live tables via a recompute-everyone management command. See CLAUDE.md.

    total_score = film_points + bonus_points (stored separately for the
    breakdown UI and for tuning the ~75/25 split).

    films_count is a raw count of ALL films the user has seen — collection-
    agnostic and including honorable mentions. It is NOT a score component
    (film_points is); it's just the "how many films seen" tally.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="score",
    )
    total_score = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    film_points = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    bonus_points = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    films_count = models.IntegerField(default=0)  # raw total films seen (all films)
    collections_completed = models.IntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user}: {self.total_score}"
