"""Retry campaign validations whose background thread vanished.

An add/replace campaign kicks its AI validation on a daemon thread; a dyno restart
mid-run leaves it stuck in VALIDATING (the existing collection-build reaper filters
COLLECTION_BUILD and won't touch it). This idempotent command re-runs validation
for any campaign that has sat in VALIDATING past ``--idle-seconds`` (default 600).
``run_validation`` re-checks status, so racing the live thread is safe.
"""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from campaigns.models import Campaign
from campaigns.validation import _notify_validation_failure, run_validation

_DEFAULT_IDLE = 600


def _retry_one(campaign_pk):
    try:
        run_validation(campaign_pk)
        return True
    except Exception as exc:
        _notify_validation_failure(campaign_pk, exc)
        return False


class Command(BaseCommand):
    help = "Re-run stalled campaign validations (background-thread safety net)."

    def add_arguments(self, parser):
        parser.add_argument("--idle-seconds", type=int, default=_DEFAULT_IDLE)

    def handle(self, *args, **options):
        cutoff = timezone.now() - timedelta(seconds=options["idle_seconds"])
        stalled = list(
            Campaign.objects.filter(
                status=Campaign.Status.VALIDATING, updated_at__lt=cutoff
            ).values_list("pk", flat=True)
        )
        retried = sum(_retry_one(pk) for pk in stalled)
        self.stdout.write(f"Retried {retried}/{len(stalled)} stalled validation(s).")
