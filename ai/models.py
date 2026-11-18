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
        AUTEUR_SOURCES = "auteur_sources", "Auteur sources"
        AUTEUR_ARTICLE = "auteur_article", "Auteur article"
        WATCH_GUIDE = "watch_guide", "Watch Guide writing"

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


class AuteurSource(models.Model):
    """A holistic, career-spanning source (article / interview / video) about one
    Auteur, gathered for a Substack guide. Two origins: ``ai`` (found by the
    ``auteur_sources`` LLM run, arrives as a ``candidate`` for the editor to keep
    or discard) and ``manual`` (a link the editor added, kept by default). The
    ``kept`` rows are the final curated source list — the input to a later step.

    Keyed to the Auteur ``Collection`` (lens == "auteurs"). ``(collection, url)``
    is unique so re-running the finder / re-adding a link is idempotent.
    """

    class Kind(models.TextChoices):
        ARTICLE = "article", "Article"
        INTERVIEW = "interview", "Interview"
        VIDEO = "video", "Video"
        OTHER = "other", "Other"

    class Origin(models.TextChoices):
        AI = "ai", "Found by AI"
        MANUAL = "manual", "Added manually"

    class Status(models.TextChoices):
        CANDIDATE = "candidate", "Candidate"  # AI-found, awaiting a keep/discard
        KEPT = "kept", "Kept"  # in the final source list
        DISCARDED = "discarded", "Discarded"

    collection = models.ForeignKey(
        "catalog.Collection", on_delete=models.CASCADE, related_name="auteur_sources"
    )
    url = models.URLField(max_length=600)
    title = models.CharField(max_length=300)
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.ARTICLE)
    origin = models.CharField(max_length=8, choices=Origin.choices, default=Origin.AI)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.CANDIDATE
    )
    # The finder's one-line note on what the piece is / why it's holistic.
    summary = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["collection", "url"], name="uniq_auteur_source_url"
            )
        ]
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.title} · {self.collection_id} · {self.status}"


class AuteurArticle(models.Model):
    """The in-progress Substack guide for one Auteur — built section by section from
    the auteur's kept sources by the ``auteur_article`` LLM run, then hand-edited.

    One row per Auteur ``Collection``. ``content`` is rendered HTML (headings, bullet
    lists, attributed source links) suitable for pasting straight into the Substack
    editor; the editor tweaks it in place and saves. Regenerating overwrites it.
    """

    collection = models.OneToOneField(
        "catalog.Collection",
        on_delete=models.CASCADE,
        related_name="auteur_article",
    )
    content = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Article · {self.collection_id}"
