from django.apps import AppConfig


class OpsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "ops"

    def ready(self):
        # Show every record's primary key in all admin change-lists.
        from . import admin_patches

        admin_patches.apply()

        # Register the production env-var readiness system checks.
        from . import checks  # noqa: F401
