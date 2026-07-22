from django.db import migrations

QUESTION = "What is CineBrats? Who's it for?"

ANSWER = """\
CineBrats is a curated guide to the canon of film history, and a way to see how much of it you've actually seen.

It organizes cinema into **Collections** — bounded, opinionated sets of films drawn from the movements, directors, and all-time lists that define the medium. As you log the films you've seen, your coverage of that canon resolves into a single number, your **Cinephilia Score** — a measure of depth rather than volume. You can then set goals: choose the Collections you want to complete, and work toward them.

The aim isn't to catalog everything you watch. It's to offer a map of the essential canon, and a considered path deeper into it.

### Who it's for

CineBrats is for people who take film seriously — viewers ready to move past the obvious classics into the fuller canon, and who want some structure to guide the way. If you've ever set out to finish a director's essential run, or wondered how much of film history you've genuinely covered, it's built for you.

It isn't a social feed or a watch diary; other services do that well, and CineBrats doesn't try to. It's a narrower, more deliberate thing: a curated guide for deepening a love of film you already have."""


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.update_or_create(
        question=QUESTION,
        defaults={"answer": ANSWER, "order": 5},   # order 5 = above the existing 10
    )


def backward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.filter(question=QUESTION).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0054_faq_tighten_centrality"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
