from django.db import migrations

# The Cinephilia Score "standing" feature (named tiers + percentile) has been
# retired. Remove its DB config — the ops.Setting seeded by scoring/0005. Reverse
# re-seeds the old default ladder so a rollback restores the prior state.
_TIERS_KEY = "cinephilia_tiers"
_DEFAULT_TIERS = "\n".join(
    [
        "2 Encyclopedic",
        "10 Devout",
        "25 Well-Versed",
        "50 Conversant",
        "100 Curious",
    ]
)


def unseed_setting(apps, schema_editor):
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.filter(key=_TIERS_KEY).delete()


def reseed_setting(apps, schema_editor):
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.update_or_create(key=_TIERS_KEY, defaults={"value": _DEFAULT_TIERS})


class Migration(migrations.Migration):
    dependencies = [
        ("scoring", "0007_seed_scoring_singletons"),
        ("ops", "0065_faq_campaigns"),
    ]

    operations = [
        migrations.RunPython(unseed_setting, reseed_setting),
    ]
