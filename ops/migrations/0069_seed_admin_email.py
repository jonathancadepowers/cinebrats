"""Seed the ``admin_email`` Setting — the site owner's inbox for operational
emails (e.g. the new-visitor Conversion alerts). Idempotent; a hand-edited value
in ``/admin`` survives re-runs. Registered in ``ops/config_manifest.py``."""

from django.db import migrations

KEY = "admin_email"
DEFAULT = "hi@jonathanpowers.ai"


def seed(apps, schema_editor):
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.get_or_create(key=KEY, defaults={"value": DEFAULT})


def unseed(apps, schema_editor):
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.filter(key=KEY).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0068_seed_ai_goal_rec_seen_cap"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
