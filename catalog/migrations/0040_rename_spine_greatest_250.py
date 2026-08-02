from django.db import migrations

_SPINE_SLUG = "the-greatest-films-of-all-time"
_OLD_NAME = "Greatest Films of All Time"
_NEW_NAME = "Greatest 250 Films of All Time"

_BEYOND_SLUG = "beyond-250-the-rest-of-the-greatest-films-of-all-t"
_OLD_BEYOND = "Greatest Films of All Time top 250"
_NEW_BEYOND = "Greatest 250 Films of All Time"


def _rename(apps, old, new, old_beyond, new_beyond):
    Collection = apps.get_model("catalog", "Collection")
    # Rename the spine (slug is stable and never regenerated, so [[coll:]] links
    # and /c/<slug>/ URLs keep working). No-op on a DB without the spine (tests).
    Collection.objects.filter(slug=_SPINE_SLUG, is_spine=True).update(name=new)
    # The Beyond 250 short description names the spine + "top 250"; the count now
    # lives in the name, so collapse the redundancy. Read-modify-write so it only
    # touches the row when present (Beyond 250 exists on prod only).
    for c in Collection.objects.filter(slug=_BEYOND_SLUG):
        if c.short_description and old_beyond in c.short_description:
            c.short_description = c.short_description.replace(old_beyond, new_beyond)
            c.save(update_fields=["short_description"])


def forward(apps, schema_editor):
    _rename(apps, _OLD_NAME, _NEW_NAME, _OLD_BEYOND, _NEW_BEYOND)


def backward(apps, schema_editor):
    _rename(apps, _NEW_NAME, _OLD_NAME, _NEW_BEYOND, _OLD_BEYOND)


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0039_shorten_lists_lens_description"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
