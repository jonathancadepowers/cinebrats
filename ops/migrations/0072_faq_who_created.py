"""Seed the "Who created CineBrats?" FAQ — the /logger pairing-results prose links
"solo developer" to its permalink (/guide/#who-created-cinebrats). Idempotent; a
hand-edited entry in /admin survives re-runs. FAQ presence is checked in
``ops/config_manifest.py`` (any entry satisfies it)."""

from django.db import migrations
from django.db.models import Max

SLUG = "who-created-cinebrats"
QUESTION = "Who created CineBrats?"
ANSWER = (
    "CineBrats is a one-person passion project — built and run by a single "
    "developer who loves movies and wanted a sharper way to measure film "
    "literacy and chart a path deeper into the canon.\n\n"
    "It's free, has no ads, and takes no money from investors or studios. It's "
    "in early beta, which means your feedback genuinely shapes what gets built "
    "next. Found a bug, want a feature, disagree with a bit of curation? Write "
    "in: [hello@cinebrats.com](mailto:hello@cinebrats.com)."
)


def seed(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    mx = Faq.objects.aggregate(m=Max("order"))["m"] or 0
    Faq.objects.get_or_create(
        slug=SLUG,
        defaults={"question": QUESTION, "answer": ANSWER, "order": mx + 1},
    )


def unseed(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.filter(slug=SLUG).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0071_faq_spine_link_any_url"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
