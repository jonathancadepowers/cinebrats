"""Re-generate the backfilled feed so film/collection titles are bolded.

Messages are built by the ``*.tracking`` helpers (now emitting ``<b>`` around
titles) and frozen at emit time, so the rows created by the 0002 backfill are
still un-bolded. Tracking is a brand-new feature with no real user data yet, so
we simply clear the feed and re-run the backfill through the current helpers —
the keyed emits make it deterministic. On a fresh environment (where 0002 already
produced bolded rows) this is a harmless regenerate.
"""

from django.db import migrations


def rebold(apps, schema_editor):
    from campaigns import tracking as ctrack
    from campaigns.models import Campaign, CampaignVote
    from editorial import tracking as etrack
    from editorial.models import Vote

    apps.get_model("tracking", "TrackerEvent").objects.all().delete()

    for c in Campaign.objects.select_related("collection", "remove_film"):
        ctrack.on_created(c)
        if c.status == "voting" and c.validation_decision == "accepted":
            ctrack.on_validation_result(c, accepted=True)
        elif c.status == "validation_rejected":
            ctrack.on_validation_result(c, accepted=False)
        elif c.status == "enacted":
            ctrack.on_enacted(c)
        elif c.status == "expired":
            ctrack.on_expired(c)

    votes = CampaignVote.objects.select_related(
        "campaign", "campaign__collection", "campaign__remove_film"
    )
    for v in votes:
        if v.campaign.proposer_id != v.user_id:
            ctrack.on_voted(v.campaign, v.user_id)

    for v in Vote.objects.select_related("nomination", "type"):
        etrack.on_vote(v)


class Migration(migrations.Migration):
    dependencies = [("tracking", "0004_alter_trackerevent_source")]

    operations = [migrations.RunPython(rebold, migrations.RunPython.noop)]
