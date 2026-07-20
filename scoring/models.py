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
    agnostic. It is NOT a score component (film_points is); it's just the
    "how many films seen" tally.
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


class ScoringWeights(models.Model):
    """The tunable Cinephilia Score weights, editable in the admin console.

    A singleton (always exactly one row, pk=1 — use ``load()``). The scoring
    engine reads these on every computation, so changing them here re-tunes the
    whole score live. Defaults are the calibrated starting values; the formula's
    shape (√ diminishing returns, auteur = 0 per-film, spine premium) is fixed in
    ``scoring.scoring`` and not configurable.

    Per-film value = base_z + movement_weight·√(movements)
                            + list_weight·√(lists) + spine_premium·(on spine?).
    Completion bonus = completion_<lens>·√(collection size).
    """

    # ── Per-film value ──
    base_z = models.FloatField(
        default=1.0, verbose_name="Base (per film seen)",
        help_text="Points for seeing any catalog film — the unit everything else is measured against.")
    movement_weight = models.FloatField(
        default=0.25, verbose_name="Movement membership",
        help_text="Added per Movement a film belongs to, times the square root of the count.")
    list_weight = models.FloatField(
        default=0.5, verbose_name="List membership",
        help_text="Added per List a film belongs to, times the square root of the count.")
    spine_premium = models.FloatField(
        default=1.5, verbose_name="Spine premium",
        help_text="Flat bonus added on top when a film is on the single spine list.")

    # ── Completion bonus (× √ collection size) ──
    completion_auteur = models.FloatField(
        default=0.79, verbose_name="Completion — Auteur",
        help_text="Bonus weight for fully completing an Auteur collection (× √size).")
    completion_movement = models.FloatField(
        default=0.99, verbose_name="Completion — Movement")
    completion_list = models.FloatField(
        default=1.19, verbose_name="Completion — List")
    completion_spine = models.FloatField(
        default=2.37, verbose_name="Completion — Spine")

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Scoring weights"
        verbose_name_plural = "Scoring weights"

    def save(self, *args, **kwargs):
        self.pk = 1  # enforce singleton
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return "Scoring weights"
