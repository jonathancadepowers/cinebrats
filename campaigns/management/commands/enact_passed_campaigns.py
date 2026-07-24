"""Safety-net reaper: enact any campaign stuck in PASSED.

The threshold-crossing vote flips a campaign to PASSED and spawns a background
enact thread; if that thread died (a dyno restart mid-run), the campaign is left
PASSED and un-enacted. This idempotent command — run on a schedule — enacts them.
``enact()`` row-locks + re-checks status, so a race with the live thread is safe.
"""

from django.core.management.base import BaseCommand

from campaigns.models import Campaign
from campaigns.services import _notify_enact_failure, enact


def _enact_one(campaign):
    """Enact one campaign; on failure alert staff and leave it PASSED to retry.
    (Kept out of the loop body so the try/except isn't re-entered per iteration.)"""
    try:
        return enact(campaign).status == Campaign.Status.ENACTED
    except Exception as exc:
        _notify_enact_failure(campaign.pk, exc)
        return False


class Command(BaseCommand):
    help = "Enact any campaign left in PASSED (background-thread safety net)."

    def handle(self, *args, **options):
        enacted = sum(
            _enact_one(c)
            for c in Campaign.objects.filter(status=Campaign.Status.PASSED)
        )
        self.stdout.write(f"Enacted {enacted} passed campaign(s).")
