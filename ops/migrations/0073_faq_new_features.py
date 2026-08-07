"""Seed the "What new features does CineBrats plan to add?" FAQ — the post-signup
onboarding toast links "feedback" to its permalink
(/guide/#what-new-features-does-cinebrats-plan-to-add). Idempotent; a hand-edited
entry in /admin survives re-runs."""

from django.db import migrations
from django.db.models import Max

SLUG = "what-new-features-does-cinebrats-plan-to-add"
QUESTION = "What new features does CineBrats plan to add?"
ANSWER = (
    "Lots. CineBrats is in early beta, built by one person, and the roadmap is "
    "shaped by what the community asks for — so your feedback genuinely steers it.\n\n"
    "On deck: deeper community features (campaigns to shape the canon, editorial "
    "voting), richer profiles and sharing, more Collections across Movements, "
    "Auteurs, and Lists, and smarter taste-based recommendations. Right now the "
    "focus is growing the community and getting feedback.\n\n"
    "Have an idea or a gripe? Write in: [hello@cinebrats.com](mailto:hello@cinebrats.com)."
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
        ("ops", "0072_faq_who_created"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
