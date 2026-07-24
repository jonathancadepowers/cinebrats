"""Campaigns — community-driven requests to change a Collection's membership.

A member opens a **campaign** against a Collection to ADD a film, REMOVE a film,
or REPLACE one film with another. Add/replace campaigns first pass an AI sanity
check (does the proposed film plausibly belong?); if accepted — or immediately,
for a remove — the campaign opens for voting and must gather a configurable number
of supporting votes within a window to pass. See CLAUDE.md for the full lifecycle.

This module is the data structure only. The create/vote views, the AI-validation
background job (which will push failures to ``ops.InfraNotification`` per the
jobs-error convention), the toast flow, enactment via ``scoring.mutations``, and
the admin/collection-page UI are all built separately.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone


class CampaignType(models.TextChoices):
    """What a campaign asks to do. Shared by ``Campaign.type`` and
    ``CampaignReason.campaign_type`` (which scopes reasons to one type)."""

    ADD = "add", "Add a film"
    REMOVE = "remove", "Remove a film"
    REPLACE = "replace", "Replace a film"


# The non-terminal statuses — a campaign counts as "active" (toward the per-user
# and per-collection limits, and the duplicate-target guard) while in one of these.
# Mirrors Campaign.Status's non-terminal members; kept module-level so the partial
# unique constraints in Campaign.Meta can reference it.
ACTIVE_STATUS_VALUES = ("validating", "voting", "passed")


class CampaignReason(models.Model):
    """A pre-defined, admin-managed justification a proposer multi-selects when
    opening a campaign. Reasons are scoped to one ``campaign_type`` (add / remove /
    replace). ``code`` is the permanent key (seeded, referenced in code); ``label``
    is editable display text. Retire a used reason via ``is_active`` — never hard-
    delete it, so historical campaigns keep their justifications."""

    code = models.SlugField(max_length=50, unique=True)
    campaign_type = models.CharField(max_length=10, choices=CampaignType.choices)
    label = models.CharField(max_length=140)
    # Optional longer explanation (e.g. a future help tooltip); usually blank.
    description = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)
    # Admin-curated display order within a campaign_type — the sequence reasons
    # appear in the end-user pickers. This IS a stored display-order column (a
    # sanctioned exception to the "ordering is presentation-only" rule): the order
    # is editorial and arbitrary, derivable from no natural key, and set by
    # drag/drop in /admin. Lower sorts first.
    position = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["campaign_type", "position", "label"]
        constraints = [
            models.UniqueConstraint(
                fields=["campaign_type", "label"], name="uniq_reason_label_per_type"
            ),
        ]

    def __str__(self):
        return f"{self.get_campaign_type_display()}: {self.label}"


class Campaign(models.Model):
    """One request to change a Collection's membership, with its lifecycle."""

    class Status(models.TextChoices):
        # In-flight (non-terminal)
        VALIDATING = "validating", "Validating"  # AI check running (add/replace)
        VOTING = "voting", "Voting"  # clock running, gathering votes
        PASSED = "passed", "Passed"  # hit the vote threshold; awaiting enactment
        # Terminal
        VALIDATION_REJECTED = "validation_rejected", "Rejected by validation"
        EXPIRED = "expired", "Expired"  # window closed short of the threshold
        ENACTED = "enacted", "Enacted"  # the change was applied to the collection
        WITHDRAWN = "withdrawn", "Withdrawn"  # proposer cancelled

    class ValidationDecision(models.TextChoices):
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"

    collection = models.ForeignKey(
        "catalog.Collection", on_delete=models.CASCADE, related_name="campaigns"
    )
    proposer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="campaigns"
    )
    type = models.CharField(max_length=10, choices=CampaignType.choices)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.VALIDATING
    )
    reasons = models.ManyToManyField(CampaignReason, related_name="campaigns")

    # --- Remove target (remove + replace): an existing member of the collection.
    remove_film = models.ForeignKey(
        "catalog.Film",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="campaign_removals",
    )

    # --- New film (add + replace): a TMDB pick that may not exist locally yet.
    # Stored as a snapshot so a rejected request never creates a canon Film (the
    # "no orphan films" rule). Resolved into ``new_film`` via TMDB only on enactment.
    new_film_tmdb_id = models.IntegerField(null=True, blank=True)
    new_film_title = models.CharField(max_length=255, blank=True, default="")
    new_film_year = models.IntegerField(null=True, blank=True)
    new_film_director = models.CharField(max_length=255, blank=True, default="")
    new_film_poster_path = models.CharField(max_length=255, blank=True, default="")
    new_film_overview = models.TextField(blank=True, default="")
    new_film = models.ForeignKey(
        "catalog.Film",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="campaign_additions",
    )

    # --- AI validation (add/replace only). The background job links its run here
    # and writes the decision/reason back. A technical failure of the job keeps the
    # campaign in VALIDATING for retry (and pushes to ops.InfraNotification); only a
    # completed run yields a decision.
    orchestration = models.ForeignKey(
        "ai.Orchestration",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="campaign",
    )
    validation_decision = models.CharField(
        max_length=10, choices=ValidationDecision.choices, blank=True, default=""
    )
    validation_reason = models.TextField(blank=True, default="")
    validated_at = models.DateTimeField(null=True, blank=True)

    # --- Voting window (opens on AI accept, or at creation for a remove).
    voting_opened_at = models.DateTimeField(null=True, blank=True)
    voting_deadline = models.DateTimeField(null=True, blank=True)
    # Snapshot of the required-vote threshold at the moment voting opens, so a later
    # change to the global setting never moves the goalposts on in-flight campaigns.
    votes_required = models.PositiveIntegerField(null=True, blank=True)

    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["collection", "status"]),
            models.Index(fields=["status", "voting_deadline"]),
        ]
        constraints = [
            # The per-user cap (active campaigns across all collections) is a
            # configurable ops.Setting (campaign_max_active_per_user), so it's
            # enforced app-side with a user row-lock in the create view — a
            # partial-unique constraint could only ever express exactly 1.
            # No two active campaigns removing the same film from a collection.
            models.UniqueConstraint(
                fields=["collection", "remove_film"],
                condition=models.Q(status__in=ACTIVE_STATUS_VALUES)
                & models.Q(remove_film__isnull=False),
                name="one_active_remove_per_film",
            ),
            # No two active campaigns adding the same film to a collection.
            models.UniqueConstraint(
                fields=["collection", "new_film_tmdb_id"],
                condition=models.Q(status__in=ACTIVE_STATUS_VALUES)
                & models.Q(new_film_tmdb_id__isnull=False),
                name="one_active_add_per_film",
            ),
        ]

    def __str__(self):
        return f"{self.get_type_display()} · {self.collection} (#{self.pk})"

    # --- Derived (never stored) -------------------------------------------------

    @property
    def needs_validation(self):
        """Add/replace go through the AI sanity check; a plain remove does not."""
        return self.type in (CampaignType.ADD, CampaignType.REPLACE)

    @property
    def vote_count(self):
        return self.votes.count()

    @property
    def votes_remaining(self):
        if self.votes_required is None:
            return None
        return max(0, self.votes_required - self.vote_count)

    @property
    def is_terminal(self):
        return self.status in (
            self.Status.VALIDATION_REJECTED,
            self.Status.EXPIRED,
            self.Status.ENACTED,
            self.Status.WITHDRAWN,
        )


class CampaignVote(models.Model):
    """One member's supporting vote for a campaign. Votes count only while the
    campaign is in VOTING; one per user per campaign."""

    campaign = models.ForeignKey(
        Campaign, on_delete=models.CASCADE, related_name="votes"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="campaign_votes",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["campaign", "user"], name="uniq_campaign_vote"
            ),
        ]

    def __str__(self):
        return f"{self.user} → campaign #{self.campaign_id}"


class CampaignNotification(models.Model):
    """A per-user, must-dismiss ("sticky") toast about a campaign the user is
    involved in — the proposer's validation result, or an approved/expired outcome
    delivered to the proposer and (for approvals) every voter. Persisted so an
    offline user still sees it next load; cleared when they dismiss it (X)."""

    class Kind(models.TextChoices):
        VALIDATION_ACCEPTED = "validation_accepted", "Validation accepted"
        VALIDATION_REJECTED = "validation_rejected", "Validation rejected"
        APPROVED = "approved", "Approved"
        EXPIRED = "expired", "Expired"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="campaign_notifications",
    )
    campaign = models.ForeignKey(
        Campaign, on_delete=models.CASCADE, related_name="notifications"
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    # Null while unread; stamped when the user dismisses the sticky toast.
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "campaign", "kind"],
                name="uniq_campaign_notification",
            ),
        ]
        indexes = [models.Index(fields=["user", "acknowledged_at"])]

    def __str__(self):
        return f"{self.get_kind_display()} → {self.user} (campaign #{self.campaign_id})"
