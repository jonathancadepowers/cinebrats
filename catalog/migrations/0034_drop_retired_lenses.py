from django.db import migrations


def drop_retired_lenses(apps, schema_editor):
    """Genres and Periods were retired from the taxonomy (the canon is Movements /
    Auteurs / Lists). But 0002_seed_lenses still seeds all five, so any fresh DB —
    a new git worktree, a reset — re-inherits Genres and Periods. Drop them here so
    every ``migrate`` ends without them. Guarded on holding no collections (a
    retired lens should have none); on a DB where they were already removed this is
    a no-op."""
    Lens = apps.get_model("catalog", "Lens")
    for slug in ("genres", "periods"):
        lens = Lens.objects.filter(slug=slug).first()
        if lens and not lens.collections.exists():
            lens.delete()


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0033_collection_created_at"),
    ]

    operations = [
        migrations.RunPython(drop_retired_lenses, migrations.RunPython.noop),
    ]
