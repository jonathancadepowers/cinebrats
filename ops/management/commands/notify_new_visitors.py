"""Email an alert for each brand-new homepage visitor session Umami has recorded.

Mirrors the /admin -> Analytics -> Conversion page's notion of a "visitor": a
session whose entry page is the homepage ("/") and that isn't a pure logged-in
member (guests + signup sessions qualify). For every such session that is NEW
since the last run — and that has "settled" (been idle long enough that its event
count and conversion state won't keep changing) — it sends one email:

    New visitor: Triggered X events. Did / Did not convert.
    https://cinebrats.com/admin

Idempotent, meant for Heroku Scheduler (~every 10 min). Dedup + skip-safety:

  * A high-water mark (``ops.Setting`` ``visitor_notify_after``) holds the START
    time of the last session we emailed. Only sessions that started after it are
    candidates, processed in start-time order.
  * We stop at the first candidate that hasn't settled (last activity newer than
    ``SETTLE_MINUTES`` ago) and never advance the mark past it — so an in-flight
    session is picked up on a later run rather than skipped, and its reported
    event count reflects the finished visit.
  * The mark advances only to sessions actually emailed, so a skipped/failed run
    is safe to re-run (at-most-once scheduler with no retries).

Failures route to ``ops.InfraNotification`` (the staff alert feed), best-effort,
per the "every background job surfaces its failures" rule.
"""

from datetime import datetime, timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand
from django.utils import timezone as dj_timezone

from ops.models import InfraNotification, Log, Setting

# ISO-timestamp high-water mark: the START time of the newest session we emailed.
_MARK_KEY = "visitor_notify_after"
# Recipient: the site owner's inbox (seeded Setting); falls back to a superuser.
_EMAIL_KEY = "admin_email"

# How long a session must be idle before we consider it done (so its event count
# and conversion state have settled). Younger sessions wait for a later run.
SETTLE_MINUTES = 15
# Cap emails per run; the rest are left (still > mark) for the next run.
MAX_PER_RUN = 25
# Which Umami window to scan. The job runs often, so a few days is plenty and
# keeps the events pass cheap.
RANGE_KEY = "72h"

_ADMIN_URL = "https://cinebrats.com/admin"


def _parse_iso(ts):
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _start(session):
    """A session's start time (Umami uses ``firstAt``; fall back to ``createdAt``)."""
    return _parse_iso(session.get("firstAt") or session.get("createdAt"))


def _notify_infra_failure(message):
    """Best-effort: a notification hiccup must never mask the original failure."""
    import contextlib

    with contextlib.suppress(Exception):
        InfraNotification.push(
            "New-visitor email job failed",
            message,
            source="notify_new_visitors",
        )


def _recipient():
    email = Setting.get(_EMAIL_KEY, "").strip()
    if email:
        return email
    from django.contrib.auth import get_user_model

    admin = (
        get_user_model()
        .objects.filter(is_superuser=True)
        .exclude(email="")
        .order_by("id")
        .first()
    )
    return admin.email if admin else ""


class Command(BaseCommand):
    help = "Email an alert for each new homepage visitor session recorded by Umami."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="List who would be emailed; send nothing; don't advance the mark.",
        )

    def _record(self, result, message):
        """One ops.Log row per run so SCHEDULED runs surface a 'last run' on the
        /admin Jobs page (not just admin Run-button runs)."""
        Log.objects.create(
            source="notify_new_visitors", result=result, message=(message or "")[:5000]
        )

    def handle(self, *args, **options):
        dry = options["dry_run"]
        from siteadmin import umami

        if not umami.is_configured():
            self.stdout.write("Umami not configured — nothing to do.")
            return

        recipient = _recipient()
        if not recipient:
            msg = "No recipient (set the admin_email Setting or a superuser email)."
            self.stdout.write(self.style.WARNING(msg))
            if not dry:
                self._record(Log.Result.WARNING, msg)
            return

        try:
            sessions, _truncated = umami.list_sessions(RANGE_KEY)
            metrics = umami.session_metrics(RANGE_KEY)
        except umami.UmamiError as exc:
            msg = f"Could not fetch Umami data: {exc}"
            self.stderr.write(msg)
            self._record(Log.Result.ERROR, msg)
            _notify_infra_failure(msg)
            return

        # Homepage-entry, non-member sessions — the same filter as the Conversion page.
        visitors = [
            s
            for s in sessions
            if (metrics.get(s.get("id")) or {}).get("entry_path") == "/"
            and not (metrics.get(s.get("id")) or {}).get("member_only")
        ]

        now = dj_timezone.now()
        mark = _parse_iso(Setting.get(_MARK_KEY, ""))

        # First run ever (no watermark): don't email the pre-existing backlog —
        # just initialize the mark to now so only visitors from here on alert.
        if mark is None:
            if not dry:
                Setting.objects.update_or_create(
                    key=_MARK_KEY, defaults={"value": now.isoformat()}
                )
                self._record(
                    Log.Result.SUCCESS, "Initialized watermark; no backlog emailed."
                )
            self.stdout.write("First run — initialized watermark; no backlog emailed.")
            return

        settle_before = now - timedelta(minutes=SETTLE_MINUTES)

        # Oldest-first so the mark advances monotonically and we can stop at the
        # first un-settled session without skipping anything after it.
        candidates = [(s, _start(s)) for s in visitors]
        candidates = [(s, st) for (s, st) in candidates if st is not None]
        candidates.sort(key=lambda pair: pair[1])

        new_mark = mark
        sent = 0
        for session, started in candidates:
            if mark and started <= mark:
                continue  # already handled on a previous run
            last = _parse_iso(session.get("lastAt"))
            if last and last > settle_before:
                break  # still active — leave it (and everything newer) for later
            if sent >= MAX_PER_RUN:
                break  # rest picked up next run (they stay > the advanced mark)

            m = metrics.get(session.get("id")) or {}
            converted = bool(m.get("converted"))
            events = session.get("events")
            events = events if isinstance(events, int) else 0

            if dry:
                self.stdout.write(
                    f"  would email: {session.get('id')} — {events} events, "
                    f"{'converted' if converted else 'no convert'}, started {started}"
                )
            else:
                try:
                    _send(recipient, events, converted)
                except Exception as exc:
                    msg = f"Email send failed after {sent} sent: {exc}"
                    self.stderr.write(msg)
                    self._record(Log.Result.ERROR, msg)
                    _notify_infra_failure(msg)
                    # Persist progress so the sent ones aren't re-emailed.
                    if new_mark and (not mark or new_mark > mark):
                        Setting.objects.update_or_create(
                            key=_MARK_KEY, defaults={"value": new_mark.isoformat()}
                        )
                    return

            sent += 1
            if new_mark is None or started > new_mark:
                new_mark = started

        if dry:
            self.stdout.write(f"{sent} visitor(s) would be emailed.")
            return

        if new_mark and (not mark or new_mark > mark):
            Setting.objects.update_or_create(
                key=_MARK_KEY, defaults={"value": new_mark.isoformat()}
            )

        msg = f"Emailed {sent} new visitor(s) to {recipient}."
        self.stdout.write(self.style.SUCCESS(msg))
        self._record(Log.Result.SUCCESS, msg)


def _send(recipient, events, converted):
    verdict = "Did convert." if converted else "Did not convert."
    body = f"New visitor: Triggered {events} events. {verdict}\n\n{_ADMIN_URL}\n"
    send_mail(
        subject="New CineBrats visitor",
        message=body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[recipient],
        fail_silently=False,
    )
