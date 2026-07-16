from django.db import migrations

from ops.faq_content import ANSWER, QUESTION


def update_faq(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.update_or_create(question=QUESTION, defaults={"answer": ANSWER})


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0006_update_faq_concise_case"),
    ]

    operations = [
        migrations.RunPython(update_faq, migrations.RunPython.noop),
    ]
