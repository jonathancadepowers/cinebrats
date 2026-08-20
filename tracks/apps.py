from django.apps import AppConfig


class TracksConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tracks"

    def ready(self):
        # Register the activity-feed hooks + the "Your Tracks" group.
        from . import tracking  # noqa: F401
