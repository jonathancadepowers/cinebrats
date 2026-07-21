from django.db import migrations


def seed(apps, schema_editor):
    ScoringWeightsVersion = apps.get_model("scoring", "ScoringWeightsVersion")
    CanonVersion = apps.get_model("scoring", "CanonVersion")
    # Initial weights version (model defaults are the calibrated starting values).
    if not ScoringWeightsVersion.objects.exists():
        ScoringWeightsVersion.objects.create(note="Initial version")
    # Canon index freshness stamp.
    CanonVersion.objects.get_or_create(id=1, defaults={"version": 1})


def unseed(apps, schema_editor):
    # Leave rows in place on reverse — they're harmless singletons.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("scoring", "0006_canonversion_scoreevent_scoreeventitem_and_more"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
