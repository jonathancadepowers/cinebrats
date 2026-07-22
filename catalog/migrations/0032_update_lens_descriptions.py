"""Update the three active Lens descriptions to the current editorial copy.

The originals came from ``0002_seed_lenses`` (the "Who vouched for it? …" /
"What moment did it come from? …" question-prefixed definitions). The copy was
later revised in dev to a single clean definition sentence per Lens, but that
edit lived only in the dev DB — so a freshly-reseeded prod still showed the old
text. This migration sets the revised copy on existing rows (idempotent; keyed
by slug). Only the three active Lenses are touched (genres/periods are retired).
"""

from django.db import migrations

DESCRIPTIONS = {
    "lists": (
        "A List is a curated best-of — all-time or by category — from respected "
        "polls and critics."
    ),
    "movements": (
        "A Movement is a wave of films bound by a shared style, place, and moment."
    ),
    "auteurs": (
        "An Auteur is a director whose films all carry the same unmistakable "
        "fingerprint."
    ),
}


def set_descriptions(apps, schema_editor):
    Lens = apps.get_model("catalog", "Lens")
    for slug, desc in DESCRIPTIONS.items():
        Lens.objects.filter(slug=slug).update(description=desc)


def noop(apps, schema_editor):
    # The prior text is historical; don't restore it on reverse.
    pass


class Migration(migrations.Migration):
    dependencies = [("catalog", "0031_heroimage")]
    operations = [migrations.RunPython(set_descriptions, noop)]
