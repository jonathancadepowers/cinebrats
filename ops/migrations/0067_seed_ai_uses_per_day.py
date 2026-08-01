"""Seed the ``ai_uses_per_day`` Setting — how many AI features a user may use per
24h (goal recommendation, etc.). Default 1. Idempotent; a hand-edited value in
``/admin`` survives re-runs. Registered in ``ops/config_manifest.py``."""

from django.db import migrations

KEY = "ai_uses_per_day"
DEFAULT = "1"


def seed(apps, schema_editor):
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.get_or_create(key=KEY, defaults={"value": DEFAULT})


def unseed(apps, schema_editor):
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.filter(key=KEY).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0066_faq_hidden"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
