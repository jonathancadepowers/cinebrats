from django.db import migrations


def mint_badges(apps, schema_editor):
    """Mint the expert badge for every pre-existing collection (new ones get it
    in Collection.save). Idempotent: rows that already have art are skipped."""
    from catalog.badge import generate_badge

    Collection = apps.get_model("catalog", "Collection")
    for c in Collection.objects.filter(badge_svg="").select_related("lens"):
        c.badge_svg = generate_badge(c)
        c.save(update_fields=["badge_svg"])


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [("catalog", "0041_collection_badge_svg")]

    operations = [migrations.RunPython(mint_badges, noop)]
