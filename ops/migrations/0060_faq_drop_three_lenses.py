import re

from django.db import migrations

# The "CineBrats Three Lenses" section repeats what the term list just above it
# already conveys; drop it. Removes the heading + its three bullets, leaving the
# "The Full Landscape" heading to follow the term list directly.
SECTION = re.compile(r"### CineBrats Three Lenses.*?(?=### The Full Landscape)", re.S)


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for f in Faq.objects.all():
        if "### CineBrats Three Lenses" in f.answer:
            f.answer = SECTION.sub("", f.answer)
            f.save(update_fields=["answer"])


def backward(apps, schema_editor):
    # One-way removal.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0059_faq_tree_graphic"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
