"""Production env-var readiness checks.

Registered as Django system checks, so they run automatically before management
commands — including the ``migrate`` in Heroku's release phase. A missing
CRITICAL var raises an Error (which aborts the release, blocking the deploy); a
missing FEATURE var only Warns (the app still runs, the feature is off). The
whole thing is a no-op when ``DEBUG`` is on (dev / CI), so it only bites in prod.
"""

import os

from django.conf import settings
from django.core import checks

# The app is broken or insecure without these — a prod deploy must have them.
CRITICAL_ENV = ("SECRET_KEY", "DATABASE_URL", "FIELD_ENCRYPTION_KEY")

# A specific feature degrades without these, but the app still boots — warn only.
FEATURE_ENV = (
    "TMDB_API_KEY",  # film ingestion / hydration
    "GOOGLE_CLIENT_ID",  # Google sign-in
    "GOOGLE_CLIENT_SECRET",
    "APPLE_CLIENT_ID",  # Sign in with Apple
    "APPLE_TEAM_ID",
    "APPLE_KEY_ID",
    "APPLE_PRIVATE_KEY",
    "APPLE_DOMAIN_ASSOCIATION",  # Apple domain-verification file
    "UMAMI_WEBSITE_ID",  # Umami analytics tracker (off if unset)
    "ORIGIN_SHARED_SECRET",  # origin lockdown — direct-origin access blocked if set
    "AWS_STORAGE_BUCKET_NAME",  # durable media (banner uploads) — S3/R2; local & ephemeral without it
)


def _missing(name):
    return not os.environ.get(name, "").strip()


@checks.register()
def check_required_env(app_configs, **kwargs):
    """Validate production env vars. No-op in DEBUG (dev/CI)."""
    if settings.DEBUG:
        return []
    issues = [
        checks.Error(
            f"Required production env var {name} is not set.",
            hint=f"heroku config:set {name}=… -a cinebrats",
            id="ops.E001",
        )
        for name in CRITICAL_ENV
        if _missing(name)
    ]
    issues += [
        checks.Warning(
            f"Feature env var {name} is not set — the feature it powers is "
            "disabled/broken in production.",
            hint=f"heroku config:set {name}=… -a cinebrats",
            id="ops.W001",
        )
        for name in FEATURE_ENV
        if _missing(name)
    ]
    return issues
