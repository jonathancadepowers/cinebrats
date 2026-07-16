from django.db import migrations

from ops.faq_content import FAQS


def seed_faqs(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for row in FAQS:
        Faq.objects.update_or_create(
            question=row["question"],
            defaults={"answer": row["answer"], "order": row["order"]},
        )


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0010_alter_faq_options_faq_order"),
    ]

    operations = [
        migrations.RunPython(seed_faqs, migrations.RunPython.noop),
    ]
