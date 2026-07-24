from django.apps import AppConfig


class EditorialConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "editorial"

    def ready(self):
        # Registers the "Your Editorial Votes" tracking section.
        from . import tracking  # noqa: F401
