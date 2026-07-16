from django.core.management import call_command
from django.db import migrations


def create_cache_table(apps, schema_editor):
    # Builds the table named in settings.CACHES['default']['LOCATION']
    # ('cinebrats_cache') for the database cache backend. Idempotent.
    call_command("createcachetable")


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0025_move_greatest_sources"),
    ]

    operations = [
        migrations.RunPython(create_cache_table, migrations.RunPython.noop),
    ]
