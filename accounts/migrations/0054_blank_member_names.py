"""Members are known by their username alone.

``first_name`` / ``last_name`` are inherited ``AbstractUser`` columns that
CineBrats no longer writes or shows. Whatever a provider or a settings form
stored before this is cleared here, so no name survives in the database.
"""

from django.db import migrations


def blank_names(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    User.objects.exclude(first_name="", last_name="").update(
        first_name="", last_name=""
    )


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0053_user_dismissed_tab_notes"),
    ]

    operations = [
        migrations.RunPython(blank_names, migrations.RunPython.noop),
    ]
