"""Reclassify already-recorded voter "a campaign you voted for passed" events
from ``campaign_result`` to the new ``campaign_vote_result`` source, so they land
in the "Campaigns You've Voted On" group instead of "Your Campaigns".

Those are the only voter-facing campaign_result events, and their wording is
unique ("A campaign you voted for …"), so a message-prefix match is exact.
"""

from django.db import migrations


def forwards(apps, schema_editor):
    TrackerEvent = apps.get_model("tracking", "TrackerEvent")
    TrackerEvent.objects.filter(
        source="campaign_result", message__startswith="A campaign you voted for"
    ).update(source="campaign_vote_result")


def backwards(apps, schema_editor):
    TrackerEvent = apps.get_model("tracking", "TrackerEvent")
    TrackerEvent.objects.filter(source="campaign_vote_result").update(
        source="campaign_result"
    )


class Migration(migrations.Migration):
    dependencies = [("tracking", "0002_backfill_existing")]

    operations = [migrations.RunPython(forwards, backwards)]
