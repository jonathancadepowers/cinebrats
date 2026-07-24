"""Refresh cached TMDB data so no Film exceeds TMDB's 6-month retention cap.

TMDB's API Terms of Use forbid caching their data longer than 6 months. Our Film
rows ARE that cache (title, overview, poster_path, release_date, director,
country…). This command re-syncs any Film whose ``tmdb_synced_at`` is older than
the cutoff (default 150 days — comfortably under 6 months, so a daily/weekly
schedule never lets a row age past the cap), by re-fetching it through
``catalog.tmdb.sync_film`` (which stamps a fresh ``tmdb_synced_at``).

Idempotent — safe to re-run. Meant to run on Heroku Scheduler (a dumb trigger;
the logic lives here). A film that can't be re-synced right now (TMDB now returns
no release date, a 404, or a transient API error) is skipped and left as-is —
its old ``tmdb_synced_at`` stays put so the next run retries it. Scores are
untouched: refreshing TMDB fields never changes collection membership.

Modes:
  (default)              re-sync stale films.
  --older-than-days N    staleness threshold in days (default 150).
  --limit N              cap how many to refresh this run (0 = all, the default).
  --dry-run              list what would be refreshed; make no changes; exit 0.
"""

import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from catalog import tmdb
from catalog.models import Film
from ops.models import Log

# Refresh well before TMDB's 6-month (~182-day) cap so a scheduled run always
# re-syncs a row with margin to spare.
DEFAULT_OLDER_THAN_DAYS = 150
# Small politeness delay between TMDB calls (the client has no built-in backoff).
_DELAY_SECONDS = 0.25


class Command(BaseCommand):
    help = (
        "Re-sync Films whose cached TMDB data is older than the cutoff (default "
        "150 days), keeping the cache under TMDB's 6-month retention cap."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--older-than-days",
            type=int,
            default=DEFAULT_OLDER_THAN_DAYS,
            help=f"Staleness threshold in days (default {DEFAULT_OLDER_THAN_DAYS}).",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=0,
            help="Cap how many films to refresh this run (0 = all).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List what would be refreshed; make no changes; exit 0.",
        )

    def _record(self, result, message):
        """Record this run in ops.Log so the /admin Jobs page shows a "last run"
        for SCHEDULED (Heroku Scheduler) invocations too — not just runs triggered
        by the admin "Run" button (which logs via siteadmin.job_run). Dry runs do
        not record. One row per run."""
        Log.objects.create(
            source="refresh_tmdb", result=result, message=(message or "")[:5000]
        )

    def handle(self, *args, **options):
        days = options["older_than_days"]
        limit = options["limit"]
        dry = options["dry_run"]
        cutoff = timezone.now() - timedelta(days=days)

        qs = Film.objects.filter(
            Q(tmdb_synced_at__lt=cutoff) | Q(tmdb_synced_at__isnull=True)
        ).order_by("tmdb_synced_at")
        if limit and limit > 0:
            qs = qs[:limit]
        stale = list(qs.values_list("tmdb_id", "title", "tmdb_synced_at"))

        if not stale:
            msg = f"No films older than {days} days — TMDB cache is fresh."
            self.stdout.write(self.style.SUCCESS(msg))
            if not dry:
                self._record(Log.Result.SUCCESS, msg)
            return

        if dry:
            self.stdout.write(
                f"{len(stale)} film(s) would be refreshed (older than {days} days):"
            )
            for tmdb_id, title, synced in stale:
                self.stdout.write(f"  {tmdb_id}  {title}  (synced {synced})")
            return

        refreshed = failed = 0
        last = len(stale) - 1
        for i, (tmdb_id, title, _synced) in enumerate(stale):
            try:
                tmdb.sync_film(tmdb_id)
                refreshed += 1
            except Exception as exc:
                failed += 1
                self.stderr.write(f"  skip {tmdb_id} ({title}): {exc}")
            if _DELAY_SECONDS and i < last:
                time.sleep(_DELAY_SECONDS)

        msg = f"Refreshed {refreshed} film(s)"
        if failed:
            msg += (
                f"; {failed} could not be refreshed (left stale, will retry next run)"
            )
        self.stdout.write(self.style.SUCCESS(msg + "."))
        self._record(Log.Result.WARNING if failed else Log.Result.SUCCESS, msg + ".")
