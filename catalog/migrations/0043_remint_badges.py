from django.db import migrations


def remint(apps, schema_editor):
    """Re-mint every collection's badge with the current design (the art now
    prints the collection's film list, so it must be generated with memberships
    in hand). Idempotent — safe to re-run."""
    from catalog.badge import generate_badge

    Collection = apps.get_model("catalog", "Collection")
    CollectionFilm = apps.get_model("catalog", "CollectionFilm")
    for c in Collection.objects.select_related("lens"):
        titles = list(
            CollectionFilm.objects.filter(collection=c)
            .order_by("film__title")
            .values_list("film__title", flat=True)
        )
        c.badge_svg = generate_badge(c, titles, len(titles))
        c.save(update_fields=["badge_svg"])


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [("catalog", "0042_backfill_badge_svg")]

    operations = [migrations.RunPython(remint, noop)]
