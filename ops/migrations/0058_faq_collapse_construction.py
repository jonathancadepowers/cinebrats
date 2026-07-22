from django.db import migrations

NEW_QUESTION = "How are Collections constructed?"

NEW_ANSWER = """\
The editors at CineBrats decide *which* Collections to add — which movements, directors, and lists are worth building. That's where our opinion ends. Everything inside a Collection — above all, which films comprise it — is drawn from credible, leading film critics and editorial sources, not from us.

To weigh those sources, we use AI. Several frontier AI platforms — not one — systematically search across the best available criticism, weigh the differing judgments against one another, and work toward a final selection. Relying on multiple independent models rather than a single one is deliberate: it reduces the influence of any one system's bias. A human editor reviews the result before it's published.

The specifics are tuned to each kind of Collection — a Movement, an Auteur's essential films, and an all-time List each call for a slightly different approach — but the principle is constant: the opinions that shape a Collection are the field's, not ours."""


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    # Repurpose the "films selected" entry (order 20, funnel icon) as the single
    # condensed construction answer; drop the Auteurs and Lists prompt entries.
    for f in Faq.objects.all():
        if "selected for inclusion within a Collection" in f.question:
            f.question = NEW_QUESTION
            f.answer = NEW_ANSWER
            f.save(update_fields=["question", "answer"])
    Faq.objects.filter(question__contains="Auteurs and their works selected").delete()
    Faq.objects.filter(question__contains="How do Lists work").delete()


def backward(apps, schema_editor):
    # One-way: the removed prompt-heavy entries are not restored.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0057_faq_seed_icons"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
