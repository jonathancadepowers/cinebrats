from django.db import migrations


def backfill(apps, schema_editor):
    """Every film the ledger records being added to or removed from a
    collection has been in the canon, whether or not it still is. A collection
    deleted outright left no per-film record, so those films stay unmarked."""
    Film = apps.get_model("catalog", "Film")
    ScoreEvent = apps.get_model("scoring", "ScoreEvent")
    Film.objects.filter(
        id__in=ScoreEvent.objects.filter(
            kind__in=["membership_added", "membership_removed"], film__isnull=False
        ).values_list("film_id", flat=True)
    ).update(ever_in_canon=True)


class Migration(migrations.Migration):
    dependencies = [
        ("scoring", "0010_scoringweightsversion_auteur_weight"),
        ("catalog", "0044_film_ever_in_canon"),
    ]

    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
