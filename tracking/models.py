"""The generic per-user "Things You're Tracking" feed.

One append-only table (``TrackerEvent``) backs the chronological feed shown on
``/settings``. Any component records an event with the single DRY push API
``TrackerEvent.emit(...)`` — mirroring ``ops.InfraNotification.push`` — so adding
a new kind of tracked thing is a new ``source`` value + one ``emit`` call, never
a new table or UI.

Decoupling: a subject is a **loose reference** (``subject_type`` string +
``subject_id`` int), never a cross-app FK — so ``tracking`` imports nothing from
``campaigns``/``catalog``/``editorial``; those apps depend on it, not the reverse
(same rule as ``ops.InfraNotification``'s ``related_pk``).

The *grouped* top-of-section ("what am I tracking right now, with live status")
is computed, not stored — see ``tracking/registry.py``.
"""

import contextlib

from django.conf import settings
from django.db import models
from django.utils import timezone


class TrackerEvent(models.Model):
    """One row in a user's tracking feed — a point-in-time fact with a rendered
    ``message`` and a ``url`` to the thing it's about. Append-only history."""

    class Source(models.TextChoices):
        # Phase 1 — implicit relationships (no follow edge needed).
        CAMPAIGN_CREATED = "campaign_created", "Campaign started"
        CAMPAIGN_RESULT = "campaign_result", "Campaign result"  # your own campaign
        CAMPAIGN_VOTED = "campaign_voted", "Campaign vote"
        CAMPAIGN_VOTE_RESULT = "campaign_vote_result", "Voted-campaign result"
        EDITORIAL_VOTE = "editorial_vote", "Editorial vote"
        TRACK_CREATED = "track_created", "Track started"
        LETTERBOXD_SYNCED = "letterboxd_synced", "Synced from Letterboxd"
        GOAL_SET = "goal_set", "Goal set"
        GOAL_EMAIL = "goal_email", "Goals email sent"
        # Phase 2 will add: user_followed, collection_followed, collection_update…

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="tracker_events",
    )
    source = models.CharField(max_length=40, choices=Source.choices)
    # The line shown to the user (rendered at emit time — a frozen historical fact).
    message = models.CharField(max_length=300)
    url = models.CharField(max_length=300, blank=True, default="")
    # Loose reference to the subject (NO cross-app FK). e.g. ("campaign", 42).
    subject_type = models.CharField(max_length=30, blank=True, default="")
    subject_id = models.PositiveIntegerField(null=True, blank=True)
    # Idempotency: a non-blank key is unique per user, so re-emitting the same
    # singular fact ("you voted for X") is a no-op. Blank = a repeatable event.
    key = models.CharField(max_length=120, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    # Present from day one so unread/badges are a purely additive later feature;
    # unused in v1.
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "-created_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "key"],
                condition=~models.Q(key=""),
                name="uniq_tracker_event_key",
            ),
        ]

    # source → an icon key the templates map to a shared SVG (see _tracker_icon).
    _ICON = {
        "campaign_created": "flag",
        "campaign_result": "flag",
        "campaign_voted": "vote",
        "campaign_vote_result": "vote",
        "editorial_vote": "check",
        "letterboxd_synced": "check",
        "goal_set": "flag",
        "goal_email": "dot",
    }

    @property
    def icon(self):
        return self._ICON.get(self.source, "dot")

    def __str__(self):
        return f"{self.get_source_display()} → {self.user_id}: {self.message[:40]}"

    @classmethod
    def emit(cls, user, source, message, url="", *, subject=None, key=""):
        """Append an event to ``user``'s feed. **Best-effort** — a feed hiccup must
        never break the action that triggered it (the caller shouldn't need its own
        try/except). ``user`` may be a User instance or a pk. ``subject`` is a
        ``(subject_type, subject_id)`` tuple. When ``key`` is given the write is
        idempotent (unique per user), so lifecycle hooks can fire repeatedly."""
        subject_type, subject_id = subject or ("", None)
        who = {"user_id": user} if isinstance(user, int) else {"user": user}
        defaults = {
            "source": source,
            "message": (message or "")[:300],
            "url": (url or "")[:300],
            "subject_type": subject_type or "",
            "subject_id": subject_id,
        }
        try:
            if key:
                obj, _ = cls.objects.get_or_create(**who, key=key, defaults=defaults)
                return obj
            return cls.objects.create(**who, **defaults)
        except Exception:  # best-effort — never propagate a feed failure
            return None

    @classmethod
    def drop(cls, user, key):
        """Remove a keyed event (e.g. the user un-voted / un-followed, so the
        'you voted for X' fact no longer holds). Best-effort, no-op if absent."""
        if not key:
            return
        who = {"user_id": user} if isinstance(user, int) else {"user": user}
        with contextlib.suppress(Exception):  # best-effort
            cls.objects.filter(**who, key=key).delete()
