"""Make Collection.slug globally unique (was unique only per-Lens) so each
collection resolves to exactly one page at /c/<slug>/. Any cross-Lens slug
collisions are re-suffixed first, keeping the earliest occurrence, so the unique
constraint applies cleanly (a no-op where slugs are already distinct)."""

from django.db import migrations, models
from django.utils.text import slugify


def dedupe_slugs(apps, schema_editor):
    Collection = apps.get_model("catalog", "Collection")
    seen = set()
    for c in Collection.objects.order_by("pk"):
        base = c.slug or slugify(c.name) or "collection"
        slug, n = base, 2
        while slug in seen:
            slug = f"{base}-{n}"
            n += 1
        if slug != c.slug:
            c.slug = slug
            c.save(update_fields=["slug"])
        seen.add(slug)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0033_collection_created_at"),
    ]

    operations = [
        migrations.RunPython(dedupe_slugs, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="collection",
            name="slug",
            field=models.SlugField(unique=True),
        ),
    ]
