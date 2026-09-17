"""Sweep stale ``PendingLetterboxdImport`` rows.

A guest's parsed Letterboxd export waits here for the account that will claim
it. Most are claimed within minutes; one whose visitor never signed up would
otherwise sit forever. This deletes unclaimed rows older than
``PendingLetterboxdImport.UNCLAIMED_TTL_DAYS`` and claimed rows older than a
day (their payload is spent — the import ran and the ``LetterboxdImport`` row
keeps the record). Idempotent; safe to run on any schedule (Heroku Scheduler,
daily).
"""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts.models import PendingLetterboxdImport

CLAIMED_TTL_DAYS = 1


class Command(BaseCommand):
    help = "Delete stale pending (guest) Letterboxd imports."

    def handle(self, *args, **options):
        now = timezone.now()
        unclaimed, _ = PendingLetterboxdImport.objects.filter(
            claimed_by__isnull=True,
            created_at__lt=now
            - timedelta(days=PendingLetterboxdImport.UNCLAIMED_TTL_DAYS),
        ).delete()
        claimed, _ = PendingLetterboxdImport.objects.filter(
            claimed_by__isnull=False,
            claimed_at__lt=now - timedelta(days=CLAIMED_TTL_DAYS),
        ).delete()
        self.stdout.write(
            f"Purged {unclaimed} unclaimed and {claimed} spent pending Letterboxd imports."
        )
