from django.db import models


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

    class Meta:
        ordering = ["order", "id"]
        verbose_name = "FAQ"
        verbose_name_plural = "FAQs"

    def __str__(self):
        return self.question
