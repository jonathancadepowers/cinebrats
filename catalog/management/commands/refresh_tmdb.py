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
  --missing-backdrops    instead: canon films whose stills were never fetched.
  --missing-runtime      instead: canon films whose running time is not known.
  --film TMDB_ID         instead: exactly this film (repeatable).
"""

import time
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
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

# The backfill modes: the option that asks for one, the Film field it fills
# (NULL there means "never answered"), and how each reads in the output.
_BACKFILLS = {
    "missing_backdrops": ("backdrops", "backdrops never fetched", "images"),
    "missing_runtime": ("runtime", "no running time known", "a running time"),
}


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
            "--missing-backdrops",
            action="store_true",
            help="Instead of stale films, re-sync CANON films whose backdrops "
            "have never been fetched (the Watch Guide's image row).",
        )
        parser.add_argument(
            "--missing-runtime",
            action="store_true",
            help="Instead of stale films, re-sync CANON films whose running "
            "time is not known (what tells a feature from a short).",
        )
        parser.add_argument(
            "--film",
            type=int,
            action="append",
            default=[],
            metavar="TMDB_ID",
            help="Re-sync exactly this film, stale or not (repeatable).",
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

        named = options["film"]
        modes = [key for key in _BACKFILLS if options[key]]
        if len(modes) + bool(named) > 1:
            raise CommandError(
                "--film, --missing-backdrops and --missing-runtime are separate "
                "modes; pass one."
            )
        backfill = bool(modes)
        field, wanting, answer = _BACKFILLS[modes[0]] if modes else ("", "", "")
        not_held = []
        qs = Film.objects.filter(
            Q(tmdb_synced_at__lt=cutoff) | Q(tmdb_synced_at__isnull=True)
        ).order_by("tmdb_synced_at")
        what = f"older than {days} days"
        if named:
            # Only films we hold: this re-syncs, it does not ingest, so a
            # mistyped id cannot pull an arbitrary film into the database.
            wanted = list(dict.fromkeys(named))
            qs = Film.objects.filter(tmdb_id__in=wanted).order_by("title")
            held = set(qs.values_list("tmdb_id", flat=True))
            not_held = [i for i in wanted if i not in held]
            for tmdb_id in not_held:
                self.stderr.write(f"  not held — nothing to re-sync: {tmdb_id}")
            what = "named"
        elif backfill:
            # NULL is "never asked"; an empty list of backdrops is TMDB's
            # answer and is not asked again here (the ordinary refresh
            # re-checks it in time).
            qs = (
                Film.objects.filter(
                    orphaned_via_campaign=False,
                    memberships__isnull=False,
                    **{f"{field}__isnull": True},
                )
                .distinct()
                .order_by("tmdb_id")
            )
            what = f"in the canon with {wanting}"
        # In the backfill, --limit caps films actually FILLED, not films tried:
        # one that keeps failing sits first in the order and would otherwise
        # use up the limit on every run and stall everything behind it. A named
        # film is never dropped by a limit.
        if limit and limit > 0 and not backfill and not named:
            qs = qs[:limit]
        stale = list(qs.values_list("tmdb_id", "title", "tmdb_synced_at"))

        if not stale:
            msg = f"No films {what} — "
            msg += (
                "nothing to refresh." if named or backfill else "TMDB cache is fresh."
            )
            if not_held:
                msg += f" {len(not_held)} named id(s) not held: " + ", ".join(
                    str(i) for i in not_held
                )
                self.stdout.write(msg)
            else:
                self.stdout.write(self.style.SUCCESS(msg))
            if not dry:
                self._record(
                    Log.Result.WARNING if not_held else Log.Result.SUCCESS, msg
                )
            return

        if dry:
            self.stdout.write(f"{len(stale)} film(s) would be refreshed ({what}):")
            for tmdb_id, title, synced in stale:
                self.stdout.write(f"  {tmdb_id}  {title}  (synced {synced})")
            return

        refreshed = unanswered = 0
        failed_ids = []
        last = len(stale) - 1
        for i, (tmdb_id, title, _synced) in enumerate(stale):
            try:
                film, _created = tmdb.sync_film(tmdb_id)
                if backfill and getattr(film, field) is None:
                    # TMDB answered without what was asked for: still unknown.
                    unanswered += 1
                else:
                    refreshed += 1
                if named:
                    self.stdout.write(
                        f"  {tmdb_id}  {title}: "
                        f"{len(film.backdrops or [])} backdrop(s) kept"
                    )
            except Exception as exc:
                failed_ids.append(tmdb_id)
                self.stderr.write(f"  skip {tmdb_id} ({title}): {exc}")
            if backfill and limit and limit > 0 and refreshed >= limit:
                break
            if _DELAY_SECONDS and i < last:
                time.sleep(_DELAY_SECONDS)

        failed = len(failed_ids)
        msg = f"Refreshed {refreshed} film(s)"
        if failed:
            msg += (
                f"; {failed} could not be refreshed (left stale, will retry next run)"
            )
            if backfill or named:
                msg += ": " + ", ".join(str(i) for i in failed_ids[:50])
        if unanswered:
            msg += f"; {unanswered} answered without {answer} (will be asked again)"
        if not_held:
            msg += f"; {len(not_held)} named id(s) not held: " + ", ".join(
                str(i) for i in not_held
            )
        self.stdout.write(self.style.SUCCESS(msg + "."))
        self._record(
            Log.Result.WARNING if failed or not_held else Log.Result.SUCCESS,
            msg + ".",
        )
