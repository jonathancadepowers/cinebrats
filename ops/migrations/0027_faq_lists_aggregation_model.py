from django.db import migrations

from ops.faq_content import FAQS

# The Lists FAQ question was renamed under the aggregation model; remove the
# old row so update_or_create (keyed on question text) doesn't leave an orphan.
OLD_LISTS_QUESTION = "How do you choose which Lists to include?"


def seed_faqs(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.filter(question=OLD_LISTS_QUESTION).delete()
    for row in FAQS:
        Faq.objects.update_or_create(
            question=row["question"],
            defaults={"answer": row["answer"], "order": row["order"]},
        )


class Migration(migrations.Migration):
    dependencies = [("ops", "0026_faq_lists_bullets")]
    operations = [migrations.RunPython(seed_faqs, migrations.RunPython.noop)]
