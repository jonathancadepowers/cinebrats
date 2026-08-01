"""Seed ``ai_goal_rec_seen_cap`` — the seen-fraction above which a Collection is
excluded from AI goal recommendations (already mostly consumed → not a fresh goal).
Default 0.6. Idempotent; hand-edited values survive. Registered in config_manifest."""

from django.db import migrations

KEY = "ai_goal_rec_seen_cap"
DEFAULT = "0.6"


def seed(apps, schema_editor):
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.get_or_create(key=KEY, defaults={"value": DEFAULT})


def unseed(apps, schema_editor):
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.filter(key=KEY).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0067_seed_ai_uses_per_day"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
