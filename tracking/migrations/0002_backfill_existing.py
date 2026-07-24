"""One-time backfill: seed the tracking feed from campaigns/votes/editorial votes
that already exist, so the feature doesn't launch empty for current users.

Uses the real ``campaigns.tracking`` / ``editorial.tracking`` helpers (not
historical ``apps.get_model`` shims) so the wording matches live emits exactly —
acceptable for a one-shot backfill, and every emit is keyed/idempotent so a
re-run (or overlap with a live emit) is a no-op. On a fresh prod there's no
existing data, so this is a cheap no-op.
"""

from django.db import migrations


def backfill(apps, schema_editor):
    from campaigns import tracking as ctrack
    from campaigns.models import Campaign, CampaignVote
    from editorial import tracking as etrack
    from editorial.models import Vote

    campaigns = Campaign.objects.select_related("collection", "remove_film")
    for c in campaigns:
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


def unbackfill(apps, schema_editor):
    apps.get_model("tracking", "TrackerEvent").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("tracking", "0001_initial"),
        ("campaigns", "0010_drop_per_user_constraint"),
        ("editorial", "0004_delete_suggestion"),
    ]

    operations = [
        migrations.RunPython(backfill, unbackfill),
    ]
