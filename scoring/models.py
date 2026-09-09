"""Scoring data model — three layers.

* **State** is the source of truth for the *current* score (``UserFilm`` +
  ``CollectionFilm`` + the current ``ScoringWeightsVersion``), always live-
  derivable by ``scoring.scoring``.
* **Cache** (``UserScore``) holds only the current total, for cheap cross-user
  ranking; rebuildable by ``recompute_scores``.
* **Ledger** (``ScoreEvent`` + ``ScoreEventItem``) is the append-only history —
  the one thing not derivable from current state — and drives the timeline.

``CanonVersion`` is a cache-freshness stamp for the shared per-film value index
(see ``scoring.scoring.get_canon_index``); it is not part of the score math.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone


class ScoringWeightsVersion(models.Model):
    """An immutable, dated snapshot of the tunable Cinephilia Score weights.

    The *current* formula is the row with the latest ``effective_at``. A
    recalibration **inserts a new row** — existing rows are never edited — so
    historical ledger deltas stay coherent under the weights that were in force
    when they were recorded. ``scoring.scoring`` reads ``current()`` live.

    Per-film value = base_z + auteur_weight·√(auteurs)
                            + movement_weight·√(movements)
                            + list_weight·√(lists) + spine_premium·(on spine?).
    Completion bonus = completion_<lens>·√(collection size).
    """

    effective_at = models.DateTimeField(default=timezone.now, db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    activated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    note = models.CharField(max_length=200, blank=True, default="")

    # ── Per-film value ──
    base_z = models.FloatField(
        default=0.0,
        verbose_name="Base (per film seen)",
        help_text=(
            "Points for seeing any film, canon or not. Zero by design: points "
            "come from a film's collection memberships, so a film in no "
            "collection is worth nothing."
        ),
    )
    auteur_weight = models.FloatField(
        default=0.15,
        verbose_name="Auteur membership",
        help_text="Added per Auteur collection a film belongs to, times the square root of the count. Deliberately the smallest — a great director does not by itself make a film essential.",
    )
    movement_weight = models.FloatField(
        default=0.25,
        verbose_name="Movement membership",
        help_text="Added per Movement a film belongs to, times the square root of the count.",
    )
    list_weight = models.FloatField(
        default=0.5,
        verbose_name="List membership",
        help_text="Added per List a film belongs to, times the square root of the count.",
    )
    spine_premium = models.FloatField(
        default=1.5,
        verbose_name="Spine premium",
        help_text="Flat bonus added on top when a film is on the single spine list.",
    )

    # ── Completion bonus (× √ collection size) ──
    completion_auteur = models.FloatField(
        default=0.79,
        verbose_name="Completion — Auteur",
        help_text="Bonus weight for fully completing an Auteur collection (× √size).",
    )
    completion_movement = models.FloatField(
        default=0.99, verbose_name="Completion — Movement"
    )
    completion_list = models.FloatField(default=1.19, verbose_name="Completion — List")
    completion_spine = models.FloatField(
        default=2.37, verbose_name="Completion — Spine"
    )

    class Meta:
        ordering = ["-effective_at", "-id"]
        verbose_name = "Scoring weights version"

    @classmethod
    def current(cls):
        """The active weights = the latest version. Creates a defaults row if
        none exists yet, so the scoring engine never has a missing formula."""
        obj = cls.objects.order_by("-effective_at", "-id").first()
        if obj is None:
            obj = cls.objects.create()
        return obj

    def __str__(self):
        return f"Weights @ {self.effective_at:%Y-%m-%d %H:%M}"


class CanonVersion(models.Model):
    """A single-row cache-freshness stamp for the shared per-film value index.

    ``version`` is bumped whenever an editorial change (membership add/remove,
    collection delete) or a weights change alters film values, so the cached
    ``catalog_index`` keyed by this number is recomputed on next read. Not part
    of the score math — purely cache bookkeeping.
    """

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    version = models.BigIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        self.id = 1  # enforce singleton
        super().save(*args, **kwargs)

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(id=1)
        return obj

    @classmethod
    def bump(cls):
        """Atomically advance the version (invalidates the cached index)."""
        cls.objects.get_or_create(id=1)
        cls.objects.filter(id=1).update(version=models.F("version") + 1)
        return cls.objects.get(id=1).version

    def __str__(self):
        return f"canon v{self.version}"


class UserScore(models.Model):
    """Cached current Cinephilia Score for a user (1:1). Ranking cache only —
    the leaderboard/percentile needs every user's total at once, which is too
    expensive to compute live per request. Fully rebuildable from live tables
    via ``recompute_scores``; kept current incrementally by ``scoring.mutations``.

    Deliberately holds only ``total_score`` — the film/bonus breakdown and tallies
    are derivable live and owned by the ledger, so caching them here would just
    invite drift.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        primary_key=True,
        related_name="score",
    )
    total_score = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user}: {self.total_score}"


class ScoreEvent(models.Model):
    """One occurrence that moved (some) users' scores — a first-class, site-wide
    event. User events (log/unlog/complete) touch one member; editorial events
    (membership/collection/weights) fan out to many via ``items``.

    Append-only. Deltas are frozen at write time on the items; this header holds
    the shared context, with human-readable names snapshotted into ``detail`` so
    the timeline still reads correctly after a film/collection is deleted.
    """

    class Kind(models.TextChoices):
        FILM_LOGGED = "film_logged", "Film logged"
        FILM_UNLOGGED = "film_unlogged", "Film unlogged"
        COLLECTION_COMPLETED = "collection_completed", "Collection completed"
        COLLECTION_UNCOMPLETED = "collection_uncompleted", "Collection uncompleted"
        MEMBERSHIP_ADDED = "membership_added", "Film(s) added to a collection"
        MEMBERSHIP_REMOVED = "membership_removed", "Film(s) removed from a collection"
        COLLECTION_DELETED = "collection_deleted", "Collection deleted"
        WEIGHTS_CHANGED = "weights_changed", "Scoring weights changed"
        RECONCILE = "reconcile", "Reconciliation adjustment"

    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    kind = models.CharField(max_length=32, choices=Kind.choices)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    film = models.ForeignKey(
        "catalog.Film",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    collection = models.ForeignKey(
        "catalog.Collection",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    weights_version = models.ForeignKey(
        ScoringWeightsVersion,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [models.Index(fields=["kind", "created_at"])]

    def __str__(self):
        return f"{self.get_kind_display()} @ {self.created_at:%Y-%m-%d %H:%M}"


class ScoreEventItem(models.Model):
    """One affected user's impact from a ``ScoreEvent``. ``points_delta`` is the
    signed change to their score; the component (film value vs completion bonus)
    is implied by ``event.kind``. ``total_after`` is their running total right
    after this event — powers the timeline chart and the reconciliation check
    (latest ``total_after`` == ``UserScore.total_score`` == live score).
    """

    event = models.ForeignKey(
        ScoreEvent, on_delete=models.CASCADE, related_name="items"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="score_timeline",
    )
    points_delta = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    total_after = models.DecimalField(max_digits=12, decimal_places=4, default=0)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["event", "user"], name="uniq_event_user"),
        ]
        indexes = [models.Index(fields=["user", "created_at"])]
        ordering = ["created_at", "id"]

    def __str__(self):
        return f"{self.user}: {self.points_delta:+} (@{self.event_id})"
