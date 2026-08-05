import secrets

from django.conf import settings
from django.db import models


class Webhook(models.Model):
    """A user-configured outbound webhook. CineBrats POSTs a generic JSON payload
    to ``url`` whenever the owner logs a NEW film (see ``webhooks.delivery`` +
    the ``log_film`` view). Delivery is best-effort (fire-and-forget background
    thread); a user's dead endpoint auto-disables after repeated failures and its
    status is surfaced on their /settings page — never an admin
    ``InfraNotification`` (that feed is for CineBrats' own jobs, not user URLs)."""

    MAX_PER_USER = 5  # app-level cap, enforced in the add view (not a DB constraint)
    AUTO_DISABLE_AFTER = 15  # consecutive failures → the webhook disables itself

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="webhooks"
    )
    url = models.URLField(max_length=500)
    enabled = models.BooleanField(default=True)
    # HMAC-SHA256 signing key (auto-minted on create). The receiver verifies the
    # X-CineBrats-Signature header against this to confirm the ping is genuine.
    secret = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Lightweight delivery status (shown on /settings; there's no separate log).
    last_status = models.CharField(max_length=40, blank=True, default="")
    last_error = models.CharField(max_length=300, blank=True, default="")
    last_delivered_at = models.DateTimeField(null=True, blank=True)
    failure_count = models.PositiveIntegerField(default=0)  # consecutive failures

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.user_id} → {self.url}"

    def save(self, *args, **kwargs):
        if not self.secret:
            self.secret = secrets.token_hex(32)
        super().save(*args, **kwargs)
