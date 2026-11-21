"""The site's own measurement: who visited (anonymously), what they looked at,
and which features they used.

A **Visitor** is one browser, known only by the random id in its ``cb_vid``
cookie; it carries where that browser first came from, and the member it
turned into once it signs up. A **PageView** is one HTML page served to it,
recorded on the server. An **Event** is one product action reported by the
page's script. Nothing here stores an address, an email or a query value
other than a campaign tag; ``network_hash`` is a keyed hash of the visitor's
network block, used only to spot a flood from one place.

Rows judged to come from a bot are still written, with ``is_bot`` set, so
bot volume can be measured and a misjudged person recovered. Every report
excludes them by default.
"""

from django.conf import settings
from django.db import models


class Visitor(models.Model):
    vid = models.CharField(max_length=32, unique=True)
    first_seen_at = models.DateTimeField()
    last_seen_at = models.DateTimeField()
    # First touch: written when the row is created, never updated.
    first_referrer = models.CharField(max_length=100, blank=True, default="")
    first_landing = models.CharField(max_length=200, blank=True, default="")
    first_campaign = models.CharField(max_length=40, blank=True, default="")
    first_device = models.CharField(max_length=10, blank=True, default="")
    first_country = models.CharField(max_length=2, blank=True, default="")
    # The member this browser became. Set once, never changed to another.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="visitors",
    )
    linked_at = models.DateTimeField(null=True, blank=True)
    is_bot = models.BooleanField(default=False)
    network_hash = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        indexes = [models.Index(fields=["first_seen_at"])]

    def __str__(self):
        return self.vid


class PageView(models.Model):
    visitor = models.ForeignKey(
        Visitor, on_delete=models.CASCADE, related_name="page_views"
    )
    at = models.DateTimeField(db_index=True)
    path = models.CharField(max_length=200)
    # The NAMES of the query parameters only; values are never kept, except a
    # campaign tag (ref / utm_*), which is reduced into ``campaign``.
    query_keys = models.JSONField(default=list, blank=True)
    campaign = models.CharField(max_length=40, blank=True, default="")
    referrer_host = models.CharField(max_length=100, blank=True, default="")
    device = models.CharField(max_length=10, blank=True, default="")
    country = models.CharField(max_length=2, blank=True, default="")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    status = models.PositiveSmallIntegerField()
    is_bot = models.BooleanField(default=False)

    class Meta:
        indexes = [
            models.Index(fields=["visitor", "at"]),
            models.Index(fields=["path", "at"]),
        ]

    def __str__(self):
        return f"{self.path} @ {self.at:%Y-%m-%d %H:%M}"


class Event(models.Model):
    visitor = models.ForeignKey(
        Visitor, on_delete=models.CASCADE, related_name="events"
    )
    at = models.DateTimeField(db_index=True)
    name = models.CharField(max_length=60)
    props = models.JSONField(default=dict, blank=True)
    path = models.CharField(max_length=200, blank=True, default="")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    is_bot = models.BooleanField(default=False)

    class Meta:
        indexes = [
            models.Index(fields=["name", "at"]),
            models.Index(fields=["visitor", "at"]),
        ]

    def __str__(self):
        return f"{self.name} @ {self.at:%Y-%m-%d %H:%M}"


class ExcludedNetwork(models.Model):
    """A network whose traffic is never recorded: our own home or office. Kept
    as the same keyed hash of the /24 or /48 a Visitor carries, never the
    address. Added from /admin -> Our networks."""

    network_hash = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=60)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    added_at = models.DateTimeField()

    class Meta:
        ordering = ["label", "pk"]

    def __str__(self):
        return self.label

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from .recording import forget_excluded_networks

        forget_excluded_networks()

    def delete(self, *args, **kwargs):
        result = super().delete(*args, **kwargs)
        from .recording import forget_excluded_networks

        forget_excluded_networks()
        return result
