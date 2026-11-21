"""Read each connected member's Letterboxd diary feed, at most once a day, and
log what is new (``accounts.letterboxd_sync``).

Run hourly on Heroku Scheduler. Each run takes the members whose last sync is
more than 23 hours old (never-synced first, then oldest), at most ``--limit``
of them, half a second apart, each its own transaction. Idempotent: a film
already logged is never logged twice, and the cursor only moves forward.
With no arguments it runs for real; ``--user <id>`` syncs one member now,
``--dry-run`` lists who is due and fetches nothing.

Prints ``LETTERBOXD_SYNCED=<members>``, ``LETTERBOXD_FILMS=<films logged>``
and ``LETTERBOXD_FAILED=<feeds not read>`` lines; records one ``ops.Log`` row;
pushes one ``InfraNotification`` when more than a fifth of the feeds failed.
"""

import contextlib
import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import F, Q
from django.utils import timezone

from accounts.letterboxd_sync import sync_connection
from accounts.models import LetterboxdConnection
from ops.models import InfraNotification, Log

SOURCE = "sync_letterboxd"
DUE_AFTER = timedelta(hours=23)
PAUSE_SECONDS = 0.5
FAILURE_ALERT_SHARE = 0.2


def due(now=None):
    """Active connections never synced, or last synced more than a day ago,
    never-synced first, then oldest."""
    now = now or timezone.now()
    return (
        LetterboxdConnection.objects.filter(status=LetterboxdConnection.Status.ACTIVE)
        .filter(Q(last_synced_at__isnull=True) | Q(last_synced_at__lt=now - DUE_AFTER))
        .select_related("user")
        .order_by(F("last_synced_at").asc(nulls_first=True), "pk")
    )


class Command(BaseCommand):
    help = "Log new Letterboxd diary entries for connected members (once a day each)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--user", type=int, help="Sync this one member (User.id) now."
        )
        parser.add_argument("--limit", type=int, default=200)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        if opts["user"]:
            conns = list(
                LetterboxdConnection.objects.filter(
                    user_id=opts["user"], status=LetterboxdConnection.Status.ACTIVE
                ).select_related("user")
            )
        else:
            conns = list(due()[: max(opts["limit"], 0)])

        if opts["dry_run"]:
            for c in conns:
                self.stdout.write(f"due: user {c.user_id} ({c.username})")
            self.stdout.write(f"LETTERBOXD_DUE={len(conns)}")
            return

        synced = films = failed = 0
        for i, conn in enumerate(conns):
            if i:
                time.sleep(PAUSE_SECONDS)
            try:
                result = sync_connection(conn)
            except Exception as exc:  # one member's trouble never stops the run
                result = None
                conn.last_error = f"sync failed: {exc}"[:200]
                with contextlib.suppress(Exception):
                    LetterboxdConnection.objects.filter(pk=conn.pk).update(
                        last_error=conn.last_error, last_synced_at=timezone.now()
                    )
            if result is None:
                failed += 1
                continue
            synced += 1
            films += len(result.logged)

        self.stdout.write(f"LETTERBOXD_SYNCED={synced}")
        self.stdout.write(f"LETTERBOXD_FILMS={films}")
        self.stdout.write(f"LETTERBOXD_FAILED={failed}")
        self._record(len(conns), synced, films, failed)

    def _record(self, tried, synced, films, failed):
        alert = tried and failed / tried > FAILURE_ALERT_SHARE
        msg = (
            f"{tried} member(s) due: {synced} synced, {films} film(s) logged, "
            f"{failed} feed(s) not read."
        )
        with contextlib.suppress(Exception):
            Log.objects.create(
                source=SOURCE,
                result=Log.Result.WARNING if alert else Log.Result.SUCCESS,
                message=msg,
            )
        if alert:
            with contextlib.suppress(Exception):
                InfraNotification.push(
                    "Letterboxd sync: many feeds could not be read",
                    msg,
                    source=SOURCE,
                    level=InfraNotification.Level.WARNING,
                )
