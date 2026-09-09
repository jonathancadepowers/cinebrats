"""Retire the profile Q&A in favour of the About Me blurb.

The About Me card's right column now shows ``User.bio`` instead of two chosen
question/answer pairs, so ``ProfileQuestion``/``ProfileAnswer`` and every user
answer are dropped. This is a one-way change: the answers are not recoverable
after it runs.

``bio`` also shrinks 280 → 160 to match what the card can show. Postgres refuses
that narrowing if any stored value is longer, so existing rows are truncated
first — a no-op wherever every bio already fits.
"""

from django.db import migrations, models


def truncate_long_bios(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    for pk, bio in User.objects.exclude(bio="").values_list("pk", "bio"):
        if len(bio) > 160:
            User.objects.filter(pk=pk).update(bio=bio[:160].rstrip())


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0043_userfilm_backdated"),
    ]

    operations = [
        migrations.RunPython(truncate_long_bios, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="user",
            name="bio",
            field=models.CharField(blank=True, default="", max_length=160),
        ),
        migrations.RemoveField(model_name="profileanswer", name="question"),
        migrations.RemoveField(model_name="profileanswer", name="user"),
        migrations.DeleteModel(name="ProfileQuestion"),
        migrations.DeleteModel(name="ProfileAnswer"),
    ]
