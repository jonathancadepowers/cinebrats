"""Reword the seeded reason labels into complete clauses.

The panel folds a campaign's selected reasons into one flowing sentence
("<Name> believes that …"), so each label must read as a clause with a
subject — not a bare noun phrase like "A canonical work …". Rewording here
(by permanent code) also keeps the create-modal options readable as full
statements. Idempotent and reversible.
"""

from django.db import migrations

# (code, label) — clause form so it flows after "believes that …".
NEW = {
    "add": [
        ("canonical_omission", "The film is a canonical work of this collection that's conspicuously missing."),
        ("strengthens_definition", "The film sharpens what this collection is about — a defining example."),
        ("critical_consensus", "The film is widely recognized by critics and scholars as belonging here."),
        ("fills_gap", "The film fills a real gap — a director, country, or era the collection underrepresents."),
        ("foundational_influence", "The film is foundational or hugely influential to this movement or list's lineage."),
    ],
    "remove": [
        ("poor_fit", "The film doesn't actually fit the collection's definition."),
        ("marginal", "The film is the weakest, most marginal member and dilutes the collection."),
        ("miscategorized", "The film belongs in a different collection."),
        ("redundant", "The film is redundant next to a stronger one already included."),
        ("reassessed", "The film doesn't hold up as canonical here on reassessment."),
    ],
    "replace": [
        ("more_definitive", "The new film is a more definitive example than the one it replaces."),
        ("corrects_miscategorization", "The swap keeps the slot but corrects a miscategorization."),
        ("better_represents", "The new film better represents the collection's era, movement, or thesis."),
        ("removes_redundancy", "The existing film is redundant; the new one adds something distinct."),
        ("updates_canon", "The swap updates the canon with a more widely recognized work."),
    ],
}

# The prior noun-phrase labels, for a clean reverse.
OLD = {
    "canonical_omission": "A canonical work of this collection that's conspicuously missing.",
    "strengthens_definition": "Sharpens what this collection is about — a defining example.",
    "critical_consensus": "Widely recognized by critics and scholars as belonging here.",
    "fills_gap": "Fills a real gap — a director, country, or era the collection underrepresents.",
    "foundational_influence": "Foundational or hugely influential to this movement/list's lineage.",
    "poor_fit": "Doesn't actually fit the collection's definition.",
    "marginal": "The weakest, most marginal member — it dilutes the collection.",
    "miscategorized": "Belongs in a different collection.",
    "redundant": "Redundant next to a stronger film already included.",
    "reassessed": "Doesn't hold up as canonical here on reassessment.",
    "more_definitive": "The new film is a more definitive example than the one it replaces.",
    "corrects_miscategorization": "Keeps the slot but corrects a miscategorization.",
    "better_represents": "Better represents the collection's era, movement, or thesis.",
    "removes_redundancy": "The existing film is redundant; the new one adds something distinct.",
    "updates_canon": "Updates the canon with a more widely recognized work.",
}


def forwards(apps, schema_editor):
    Reason = apps.get_model("campaigns", "CampaignReason")
    for rows in NEW.values():
        for code, label in rows:
            Reason.objects.filter(code=code).update(label=label)


def backwards(apps, schema_editor):
    Reason = apps.get_model("campaigns", "CampaignReason")
    for code, label in OLD.items():
        Reason.objects.filter(code=code).update(label=label)


class Migration(migrations.Migration):
    dependencies = [
        ("campaigns", "0006_remove_campaignvote_comment"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
