from django.apps import AppConfig


class CampaignsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "campaigns"

    def ready(self):
        # Registers the "Your Campaigns" / "Campaigns You've Voted On" tracking
        # sections (the @register decorators run on import).
        from . import tracking  # noqa: F401
