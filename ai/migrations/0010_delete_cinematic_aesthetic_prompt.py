from django.db import migrations

_NAME = "cinematic_aesthetic"


def delete_prompt(apps, schema_editor):
    Prompt = apps.get_model("ai", "Prompt")
    Prompt.objects.filter(name=_NAME).delete()


def noop(apps, schema_editor):
    # The cinematic-aesthetic feature was removed; the prompt is not restored.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("ai", "0009_alter_orchestration_kind"),
    ]

    operations = [
        migrations.RunPython(delete_prompt, noop),
    ]
