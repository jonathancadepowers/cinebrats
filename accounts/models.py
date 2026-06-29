from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from catalog.models import Collection, Film


class User(AbstractUser):
    """CineBrats user.

    Thin custom user — currently identical to Django's default, but owning the
    model lets us evolve auth (third-party-only sign-in via Google/Apple,
    email-as-identity, no passwords) without the painful AUTH_USER_MODEL
    migration later. Always reference via settings.AUTH_USER_MODEL /
    get_user_model(), never by importing this class directly elsewhere.
    """

    pass


class UserFilm(models.Model):
    """A film a user has logged as seen, with two required ratings.

    Ratings are stored as integers 0–3; the word labels live in application
    code. Both ratings are required to log a film. Ratings are decoupled from
    the CineBrats score (pure personal expression). "Seen" is the load-bearing
    fact that drives scoring/badges elsewhere.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="films_seen",
    )
    film = models.ForeignKey(
        Film,
        on_delete=models.CASCADE,
        related_name="seen_by",
    )
    quality_rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(3)]
    )
    rewatchability_rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(3)]
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "film"], name="unique_user_film"),
            models.CheckConstraint(
                check=models.Q(quality_rating__gte=0)
                & models.Q(quality_rating__lte=3),
                name="quality_rating_0_3",
            ),
            models.CheckConstraint(
                check=models.Q(rewatchability_rating__gte=0)
                & models.Q(rewatchability_rating__lte=3),
                name="rewatchability_rating_0_3",
            ),
        ]

    def __str__(self):
        return f"{self.user} saw {self.film}"


class Goal(models.Model):
    """A user's declared intent to become an expert in (complete) a Collection.

    A goal records only the target. Achievement, progress, and "expert" status
    are computed (did the user see every film in the Collection — the same
    computation that grants the Badge), never stored.

    Max 3 goals per user — enforced in application code (the goal-creation
    view), not the database, since a per-user row-count cap can't be expressed
    as a column constraint. To add a 4th, the user must delete one (no
    inactive/archived state).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="goals",
    )
    collection = models.ForeignKey(
        Collection,
        on_delete=models.CASCADE,
        related_name="goals",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "collection"], name="unique_user_goal"
            ),
        ]

    def __str__(self):
        return f"{self.user} → {self.collection}"
