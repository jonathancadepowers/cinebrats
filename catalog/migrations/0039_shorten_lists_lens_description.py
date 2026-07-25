from django.db import migrations

# The Lists lens description clipped in the /canon lens header (it was longer
# than the row could show without an ellipsis). Trim it to fit like the other
# lenses, keeping the CineBrats voice.
OLD = "A List is a curated best-of — all-time or by category — from respected polls and critics."
NEW = "A List is a curated best-of — all-time or by category — from respected polls."


def _set(description):
    def apply(apps, schema_editor):
        Lens = apps.get_model("catalog", "Lens")
        Lens.objects.filter(slug="lists").update(description=description)

    return apply


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0038_collectionfilm_added_via_campaign_and_more"),
    ]

    operations = [
        migrations.RunPython(_set(NEW), _set(OLD)),
    ]
