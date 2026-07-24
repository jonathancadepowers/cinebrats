"""Seed the campaign-reason catalog and the vote-threshold setting.

Idempotent (``update_or_create`` keyed by the reason ``code`` / the setting
``key``), so re-running refreshes labels without duplicating and it survives a DB
reset. Reasons are scoped per campaign type; labels are editable in /admin
afterwards, but ``code`` is the permanent key.
"""

from django.db import migrations

# (code, label) grouped by campaign type. Codes are permanent; labels editable.
REASONS = {
    "add": [
        ("canonical_omission", "A canonical work of this collection that's conspicuously missing."),
        ("strengthens_definition", "Sharpens what this collection is about — a defining example."),
        ("critical_consensus", "Widely recognized by critics and scholars as belonging here."),
        ("fills_gap", "Fills a real gap — a director, country, or era the collection underrepresents."),
        ("foundational_influence", "Foundational or hugely influential to this movement/list's lineage."),
    ],
    "remove": [
        ("poor_fit", "Doesn't actually fit the collection's definition."),
        ("marginal", "The weakest, most marginal member — it dilutes the collection."),
        ("miscategorized", "Belongs in a different collection."),
        ("redundant", "Redundant next to a stronger film already included."),
        ("reassessed", "Doesn't hold up as canonical here on reassessment."),
    ],
    "replace": [
        ("more_definitive", "The new film is a more definitive example than the one it replaces."),
        ("corrects_miscategorization", "Keeps the slot but corrects a miscategorization."),
        ("better_represents", "Better represents the collection's era, movement, or thesis."),
        ("removes_redundancy", "The existing film is redundant; the new one adds something distinct."),
        ("updates_canon", "Updates the canon with a more widely recognized work."),
    ],
}

# Configurable tunables, seeded into the shared ops.Setting key/value table.
SETTINGS = {
    "campaign_votes_required": "10",  # supporting votes a campaign needs to pass
    "campaign_voting_window_days": "90",  # ~3 months to gather them
}


def seed(apps, schema_editor):
    CampaignReason = apps.get_model("campaigns", "CampaignReason")
    for campaign_type, rows in REASONS.items():
        for code, label in rows:
            CampaignReason.objects.update_or_create(
                code=code,
                defaults={
                    "campaign_type": campaign_type,
                    "label": label,
                    "is_active": True,
                },
            )

    Setting = apps.get_model("ops", "Setting")
    for key, value in SETTINGS.items():
        Setting.objects.update_or_create(key=key, defaults={"value": value})


def unseed(apps, schema_editor):
    CampaignReason = apps.get_model("campaigns", "CampaignReason")
    codes = [code for rows in REASONS.values() for code, _ in rows]
    CampaignReason.objects.filter(code__in=codes).delete()
    Setting = apps.get_model("ops", "Setting")
    Setting.objects.filter(key__in=list(SETTINGS)).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("campaigns", "0001_initial"),
        ("ops", "0063_infranotification"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
