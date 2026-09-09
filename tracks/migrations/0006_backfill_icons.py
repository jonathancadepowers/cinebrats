from django.db import migrations


def seed_icons(apps, schema_editor):
    """Give tracks created before the icon field a varied default (new ones get
    one in Track.save). Idempotent — a track that already has an icon is left
    alone, so a member's own choice is never overwritten."""
    from tracks.icons import pick_for

    Track = apps.get_model("tracks", "Track")
    for t in Track.objects.filter(icon=""):
        t.icon = pick_for(t.slug)
        t.save(update_fields=["icon"])


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [("tracks", "0005_track_icon")]

    operations = [migrations.RunPython(seed_icons, noop)]
