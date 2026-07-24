"""Expire voting campaigns past their deadline.

A campaign that reaches its vote threshold flips to PASSED synchronously (in the
vote view), so any campaign still in VOTING past its deadline is by definition
short of the threshold. This idempotent command — run daily — marks each EXPIRED
and notifies the proposer (a sticky toast). Only the proposer is told an expiry;
voters are only told about approvals.
"""

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from campaigns.models import Campaign, CampaignNotification


class Command(BaseCommand):
    help = "Mark past-deadline voting campaigns EXPIRED and notify their proposers."

    def handle(self, *args, **options):
        now = timezone.now()
        expired = 0
        overdue = Campaign.objects.filter(
            status=Campaign.Status.VOTING, voting_deadline__lt=now
        )
        for campaign in overdue:
            with transaction.atomic():
                locked = Campaign.objects.select_for_update().get(pk=campaign.pk)
                if locked.status != Campaign.Status.VOTING:
                    continue
                locked.status = Campaign.Status.EXPIRED
                locked.save(update_fields=["status", "updated_at"])
                CampaignNotification.objects.get_or_create(
                    user_id=locked.proposer_id,
                    campaign=locked,
                    kind=CampaignNotification.Kind.EXPIRED,
                )
                from campaigns import tracking

                tracking.on_expired(locked)  # feed event
                expired += 1
        self.stdout.write(f"Expired {expired} campaign(s).")
