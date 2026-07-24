"""Seed the max-active-campaigns-per-collection tunable into ops.Setting.

Previously a hardcoded module constant; now an editable general setting so the
cap can be tuned in /admin without a deploy. Idempotent — only creates the key
if it's missing, so a hand-edited value survives a re-run / fresh migrate.
"""

from django.db import migrations

KEY = "campaign_max_active_per_collection"
DEFAULT = "3"


def seed(apps, schema_editor):
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.get_or_create(key=KEY, defaults={"value": DEFAULT})


def unseed(apps, schema_editor):
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.filter(key=KEY).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("campaigns", "0008_reason_position"),
        ("ops", "0063_infranotification"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
