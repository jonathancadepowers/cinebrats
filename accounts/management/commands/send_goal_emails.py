"""Send the goals email to every member it is due for (accounts.mail_goals).

Run daily on Heroku Scheduler at 14:00 UTC. With no arguments it sends only
inside the 14:00–15:00 UTC hour, so a stray run (the /admin Jobs page's Run
button) sends nothing. Idempotent: a member sent to today is not due again for
13 days. A failed send is logged and left for the next run.

``--user <id>`` (repeatable) builds and sends for those members now,
whatever the schedule (opt-outs still respected); ``--dry-run`` builds and
prints without sending; ``--html-dir <dir>`` writes each built email there.

Prints ``GOAL_EMAILS_SENT=<n>``, ``GOAL_EMAILS_FAILED=<n>`` and
``GOAL_EMAILS_DUE=<n>``; records one ``ops.Log`` row; pushes one
``InfraNotification`` when any send failed.
"""

import contextlib
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from accounts import mail_goals
from ops.models import InfraNotification, Log

SOURCE = "send_goal_emails"
SEND_HOUR = 14


class Command(BaseCommand):
    help = "Send the bi-weekly goals email to members it is due for."

    def add_arguments(self, parser):
        parser.add_argument("--user", type=int, action="append", default=[])
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--html-dir", default="")

    def _members(self, opts, now):
        users = get_user_model().objects.filter(is_active=True)
        if opts["user"]:
            return list(users.filter(pk__in=opts["user"], email_opt_out=False))
        users = users.filter(email_opt_out=False, goals__isnull=False).distinct()
        return [u for u in users if mail_goals.due(u, now)]

    def handle(self, *args, **opts):
        now = timezone.now()
        if not opts["user"] and now.hour != SEND_HOUR:
            self.stdout.write(
                f"Outside the {SEND_HOUR}:00 UTC send hour: nothing sent."
            )
            self.stdout.write("GOAL_EMAILS_DUE=0")
            return
        members = self._members(opts, now)
        sent = failed = 0
        for user in members:
            try:
                built = mail_goals.build(user)
                if built is None:
                    continue
                self._write(opts["html_dir"], user, built)
                if opts["dry_run"]:
                    self.stdout.write(
                        f"would send to user {user.pk}: {built['subject']}"
                    )
                    continue
                mail_goals.send(user, built, now)
                sent += 1
            except Exception as exc:  # one member's failure never stops the run
                failed += 1
                self.stderr.write(f"user {user.pk}: {exc}")
        self.stdout.write(f"GOAL_EMAILS_DUE={len(members)}")
        self.stdout.write(f"GOAL_EMAILS_SENT={sent}")
        self.stdout.write(f"GOAL_EMAILS_FAILED={failed}")
        if not opts["dry_run"]:
            self._record(len(members), sent, failed)

    def _write(self, folder, user, built):
        if not folder:
            return
        path = Path(folder)
        path.mkdir(parents=True, exist_ok=True)
        (path / f"goals-email-{user.pk}.html").write_text(built["html"])
        self.stdout.write(f"wrote {path / f'goals-email-{user.pk}.html'}")

    def _record(self, due, sent, failed):
        msg = f"{due} member(s) due: {sent} sent, {failed} failed."
        with contextlib.suppress(Exception):
            Log.objects.create(
                source=SOURCE,
                result=Log.Result.WARNING if failed else Log.Result.SUCCESS,
                message=msg,
            )
        if failed:
            with contextlib.suppress(Exception):
                InfraNotification.push(
                    "Goals email: some sends failed",
                    msg + " They are tried again on the next run.",
                    source=SOURCE,
                    level=InfraNotification.Level.WARNING,
                )
