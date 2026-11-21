from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self):
        from . import (
            signals,  # noqa: F401  (registers the user_signed_up receiver)
            tracking,  # noqa: F401  (registers the "Your Letterboxd" group)
        )
