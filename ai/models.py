"""Data layer for the AI collection-creation pipeline.

Three tables — no pipeline logic yet:
- ``LLM``           one row per platform we call (looked up by platform).
- ``Orchestration`` the spine: one "create a collection with AI" run.
- ``LLMLog``        every prompt/response, grouped by orchestration.

Roles (validator/curator/synthesizer/extractor) and per-step settings (web
search, thinking/effort) are hardcoded in the pipeline, NOT stored here.
All timestamps are UTC (``USE_TZ=True``; use ``timezone.now``) — see CLAUDE.md.
"""

from django.db import models
from django.utils import timezone

from .fields import EncryptedTextField


class LLM(models.Model):
    """A model we call in the pipeline. One row per platform — the pipeline
    selects the curator/synthesizer/etc. by ``platform`` (hardcoded), so editing
    ``model`` here upgrades that step without a code change."""

    class Platform(models.TextChoices):
        ANTHROPIC = "anthropic", "Anthropic"
        OPENAI = "openai", "OpenAI"
        GOOGLE = "google", "Google"

    # One row per platform — enforced unique so lookup-by-platform is unambiguous.
    platform = models.CharField(max_length=20, choices=Platform.choices, unique=True)
    # Specific model name including version (e.g. "claude-opus-4-8").
    model = models.CharField(max_length=100)
    # Link to this platform's console — where usage / billing / cost live.
    platform_console_url = models.URLField(blank=True, default="")
    # Provider API key used to call this platform — encrypted at rest (Fernet,
    # keyed by settings.FIELD_ENCRYPTION_KEY). Plaintext in Python, ciphertext
    # in the DB.
    api_key = EncryptedTextField(blank=True, default="")

    def __str__(self):
        return f"{self.get_platform_display()} · {self.model}"


class Prompt(models.Model):
    """A named, editable LLM prompt. NO prompt text is hardcoded in source — the
    pipeline loads prompts from here by ``name`` at runtime, so editing ``body``
    changes what the pipeline sends with no deploy. ``name`` is unique so lookup
    is unambiguous. (``LLMLog.body`` still records the fully-rendered text as
    sent, so editing a prompt never rewrites what a past run actually received.)
    """

    name = models.CharField(max_length=100, unique=True)
    description = models.CharField(max_length=255, blank=True, default="")
    body = models.TextField()

    # Which LLM(s) run this prompt. ``primary_llm`` is required in the admin form
    # (the model column is nullable only to keep the migration clean); a prompt
    # that runs on two platforms (e.g. the curator, on Anthropic + OpenAI) also
    # sets ``secondary_llm``. PROTECT: can't delete an LLM wired into a prompt.
    primary_llm = models.ForeignKey(
        LLM,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="primary_prompts",
    )
    secondary_llm = models.ForeignKey(
        LLM,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="secondary_prompts",
    )

    def __str__(self):
        return self.name


class Orchestration(models.Model):
    """One AI run from click to finished collection — the spine the whole
    pipeline hangs off. Generalized name (not ``CollectionBuild``) so it can host
    future orchestration types; a collection-build run fills ``lens`` /
    ``collection``, others may leave them null.

    A run exists before (and sometimes instead of) a Collection — a rejected or
    failed run still needs its record and its logs. One run → zero-or-one
    Collection.
    """

    class Kind(models.TextChoices):
        COLLECTION_BUILD = "collection_build", "Collection build"
        CONNECTIVITY_TEST = "connectivity_test", "Connectivity test"
        CAMPAIGN_VALIDATION = "campaign_validation", "Campaign validation"
        COLLECTION_PAIRING = "collection_pairing", "Collection pairing"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        VALIDATING = "validating", "Validating"
        REJECTED = "rejected", "Rejected"
        CURATING = "curating", "Curating"
        SYNTHESIZING = "synthesizing", "Synthesizing"
        RESOLVING_FILMS = "resolving_films", "Resolving films"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    kind = models.CharField(
        max_length=20, choices=Kind.choices, default=Kind.COLLECTION_BUILD
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    # Inputs (collection-build shape; nullable for generality).
    lens = models.ForeignKey(
        "catalog.Lens",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orchestrations",
    )
    description = models.TextField()  # the raw user textarea

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    error = models.TextField(blank=True, default="")

    # Live progress for the async build UI: an ordered list of step dicts
    # ({key, label, state, detail}). Written by the background job, polled by the
    # build page. ``result`` holds the finished-run summary payload (resolved
    # films, unresolved titles) the summary view renders. Both are UI/transport
    # state, not canon — the canonical output is ``collection`` + its memberships.
    progress = models.JSONField(default=list, blank=True)
    result = models.JSONField(default=dict, blank=True)

    # Output — set only on success.
    collection = models.ForeignKey(
        "catalog.Collection",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orchestration",
    )

    def __str__(self):
        return f"Orchestration #{self.pk} ({self.status})"


class LLMLog(models.Model):
    """One prompt sent to, or response received from, an LLM.

    Grouped by ``orchestration`` (``WHERE orchestration_id=X ORDER BY timestamp``
    reconstructs a whole run) and paired via ``related`` (a response points at
    the prompt it answers). ``body`` stores the fully-assembled text as sent — a
    replayable record that stays honest even if a prompt template is later edited.
    """

    class Direction(models.TextChoices):
        TO_LLM = "to_llm", "To LLM"
        FROM_LLM = "from_llm", "From LLM"

    timestamp = models.DateTimeField(default=timezone.now, editable=False)

    orchestration = models.ForeignKey(
        Orchestration, on_delete=models.CASCADE, related_name="logs"
    )
    # Links a response back to the prompt it answers (self-referential).
    related = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    # PROTECT: can't delete an LLM that has logs — swap models via the `model`
    # field instead, which keeps history intact.
    llm = models.ForeignKey(LLM, on_delete=models.PROTECT, related_name="logs")

    direction = models.CharField(max_length=10, choices=Direction.choices)
    body = models.TextField()  # full assembled prompt, or full response

    # Usage / outcome (populated on from_llm rows) — cost tracking + debugging.
    input_tokens = models.IntegerField(null=True, blank=True)
    output_tokens = models.IntegerField(null=True, blank=True)
    status = models.CharField(max_length=30, blank=True, default="")
    stop_reason = models.CharField(max_length=50, blank=True, default="")

    def __str__(self):
        return f"{self.get_direction_display()} · {self.llm} · orch#{self.orchestration_id}"
