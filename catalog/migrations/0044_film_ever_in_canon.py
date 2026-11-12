from django.db import migrations, models


def backfill(apps, schema_editor):
    """A film in a collection today, or one a campaign orphaned, has been in the
    canon. (Films the ledger remembers being added or removed are picked up by
    scoring/0011, which is the app that owns the ledger.)"""
    Film = apps.get_model("catalog", "Film")
    CollectionFilm = apps.get_model("catalog", "CollectionFilm")
    Film.objects.filter(
        id__in=CollectionFilm.objects.values_list("film_id", flat=True)
    ).update(ever_in_canon=True)
    Film.objects.filter(orphaned_via_campaign=True).update(ever_in_canon=True)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0043_remint_badges"),
    ]

    operations = [
        migrations.AddField(
            model_name="film",
            name="ever_in_canon",
            field=models.BooleanField(db_index=True, default=False),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
