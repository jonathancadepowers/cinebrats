from django.db import migrations

DEFAULTS = {
    "tracks_max_per_user": "20",
    "track_max_films": "250",
}


def seed(apps, schema_editor):
    """The Track caps are editable ops.Settings enforced in application code (a
    per-user row-count cap can't be a column constraint). Idempotent — a
    hand-edited value survives re-runs."""
    Setting = apps.get_model("ops", "Setting")
    for key, value in DEFAULTS.items():
        Setting.objects.get_or_create(key=key, defaults={"value": value})


def unseed(apps, schema_editor):
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.filter(key__in=DEFAULTS).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("tracks", "0001_initial"),
        ("ops", "0073_faq_new_features"),
    ]

    operations = [migrations.RunPython(seed, unseed)]
