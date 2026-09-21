from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.text import slugify


class InfraNotification(models.Model):
    """An operational / infrastructure message surfaced to staff in the admin
    console — e.g. a failed AI collection-build job. Distinct from ``Log`` (a
    passive audit trail): these are actionable alerts an admin is meant to see and
    clear. Each starts UNREVIEWED and an admin flips it to REVIEWED **manually**
    once they've looked at it (there's no auto-review)."""

    class Level(models.TextChoices):
        ERROR = "error", "Error"
        WARNING = "warning", "Warning"
        INFO = "info", "Info"

    class Status(models.TextChoices):
        NEW = "new", "Unreviewed"
        REVIEWED = "reviewed", "Reviewed"

    level = models.CharField(max_length=10, choices=Level.choices, default=Level.ERROR)
    # A short category key for where this came from, e.g. "collection_build".
    source = models.CharField(max_length=50, blank=True, default="")
    title = models.CharField(max_length=200)
    message = models.TextField(blank=True, default="")
    # Loose pointer to the originating object (e.g. an ai.Orchestration pk) so the
    # console can deep-link to it without coupling ops to another app's models.
    related_pk = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.NEW)
    # Who marked it reviewed, and when (both null while it's still unreviewed).
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "-created_at"])]

    def __str__(self):
        return f"[{self.get_level_display()}] {self.title}"

    @property
    def is_reviewed(self):
        return self.status == self.Status.REVIEWED

    @classmethod
    def push(cls, title, message="", *, source="", level=None, related_pk=None):
        """Record an infra message for staff. Best-effort by design — callers
        wrap this so a logging hiccup never masks the failure it's reporting."""
        return cls.objects.create(
            title=(title or "")[:200],
            message=message or "",
            source=source or "",
            level=level or cls.Level.ERROR,
            related_pk=related_pk,
        )


class Log(models.Model):
    """A lightweight operational log — one row per notable event, chiefly
    background-job runs. ``source`` identifies the job/source (e.g.
    ``check_youtube_ids``); query the latest row for a source to get its
    "last run". One table for all jobs — adding a job is a new ``source``
    value, not a new table.
    """

    class Result(models.TextChoices):
        SUCCESS = "success", "Success"
        WARNING = "warning", "Warning"
        ERROR = "error", "Error"

    source = models.CharField(max_length=100)
    result = models.CharField(
        max_length=10, choices=Result.choices, default=Result.SUCCESS
    )
    message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["source", "-created_at"])]

    def __str__(self):
        return f"{self.source} [{self.result}]"


class Setting(models.Model):
    """A general site setting: one key → one value. A single table for all
    miscellaneous, editorially-tunable knobs — adding a setting is a new ``key``,
    not a new table/model. Values are free text; a value meant as a *pool* of
    options (e.g. rotating hero titles) is stored one option per line and read
    via ``lines()`` / ``choice()``.
    """

    key = models.SlugField(max_length=100, unique=True)
    value = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["key"]

    def save(self, *args, **kwargs):
        # Normalize on every write (console form, Django admin, or code): strip
        # each line's leading/trailing whitespace and trim blank ends, so stored
        # values — single- or multi-value — are always clean.
        self.value = "\n".join(
            ln.strip() for ln in (self.value or "").splitlines()
        ).strip()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.key

    @classmethod
    def get(cls, key, default=""):
        obj = cls.objects.filter(key=key).first()
        return obj.value if obj else default

    @classmethod
    def lines(cls, key):
        """The value as a list of non-empty, stripped lines (a 'pool')."""
        return [ln.strip() for ln in cls.get(key).splitlines() if ln.strip()]

    @classmethod
    def choice(cls, key, default=""):
        """A random line from the pool at ``key``; ``default`` if the pool is
        empty. Picking happens per call, so callers get a fresh choice per load."""
        import random

        pool = cls.lines(key)
        return random.choice(pool) if pool else default


class Faq(models.Model):
    """A public FAQ entry. ``answer`` is authored in Markdown and rendered on
    the /faq page."""

    question = models.TextField()
    answer = models.TextField()
    order = models.PositiveIntegerField(default=0)  # lower = higher on the page
    # Optional inline SVG shown before the question on /guide. Staff-authored
    # markup (rendered |safe), same trust model as the HTML in ``answer``.
    icon = models.TextField(blank=True, default="")
    # Stable permalink anchor: /guide/#<slug>. Auto-minted from the question on
    # create, never regenerated (so shared links stay valid if the wording tweaks).
    slug = models.SlugField(max_length=60, unique=True, null=True, blank=True)
    # When True, the entry is kept in the DB (and the admin) but not shown on the
    # public /guide page — a soft, reversible way to pull a Q/A without deleting it.
    hidden = models.BooleanField(default=False)

    class Meta:
        ordering = ["order", "id"]
        verbose_name = "FAQ"
        verbose_name_plural = "FAQs"

    def __str__(self):
        return self.question

    @classmethod
    def url_for(cls, question_contains):
        """The /guide anchor for the first visible entry whose question contains
        ``question_contains`` — looked up rather than hardcoded, since the slug is
        minted from the question text and a reworded question would otherwise
        leave dead links scattered across the site.

        Falls back to the guide itself when the entry is missing or hidden, so a
        link never 404s and a lookup never takes a page down with it.
        """
        from django.urls import reverse

        guide = reverse("guide")
        try:
            faq = (
                cls.objects.filter(hidden=False, question__icontains=question_contains)
                .exclude(slug="")
                .first()
            )
        except Exception:  # pragma: no cover - a link must never 500 a page
            faq = None
        return f"{guide}#{faq.slug}" if faq and faq.slug else guide

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.question)[:50] or "faq"
            slug, i = base, 2
            while Faq.objects.exclude(pk=self.pk).filter(slug=slug).exists():
                slug = f"{base[:56]}-{i}"
                i += 1
            self.slug = slug
        super().save(*args, **kwargs)
