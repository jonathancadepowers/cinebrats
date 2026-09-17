"""One contact address across the Guide: hi@cinebrats.com.

The legal entries (ops/0061) and the later "who created / what's next" entries
(ops/0072, ops/0073) were seeded with two different addresses, so the live Guide
asked people to write to both. This rewrites every Faq row onto the one that is
actually monitored. Idempotent, and a no-op wherever the address is already
right (prod was corrected by hand first).
"""

from django.db import migrations

OLD = "hello@cinebrats.com"
NEW = "hi@cinebrats.com"


def _swap(apps, frm, to):
    Faq = apps.get_model("ops", "Faq")
    for f in Faq.objects.all():
        if frm in f.question or frm in f.answer:
            f.question = f.question.replace(frm, to)
            f.answer = f.answer.replace(frm, to)
            f.save(update_fields=["question", "answer"])


def forward(apps, schema_editor):
    _swap(apps, OLD, NEW)


def backward(apps, schema_editor):
    _swap(apps, NEW, OLD)


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0077_faq_letterboxd_lists"),
    ]
    operations = [migrations.RunPython(forward, backward)]
