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


class Faq(models.Model):
    """A public FAQ entry. ``answer`` is authored in Markdown and rendered on
    the /faq page."""

    question = models.TextField()
    answer = models.TextField()
    order = models.PositiveIntegerField(default=0)  # lower = higher on the page

    class Meta:
        ordering = ["order", "id"]
        verbose_name = "FAQ"
        verbose_name_plural = "FAQs"

    def __str__(self):
        return self.question
