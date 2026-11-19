"""Write the Watch Guide for every canon film that has none.

A new collection's films get their guides when it is built; this is how every
film that was already in the canon gets one, and how a film whose guide failed
gets another try.

Run with NO flags it only COUNTS — it reports how many canon films still need a
guide and writes nothing — so the ``/admin`` Jobs page's Run button (which
passes no arguments and runs inside a web request) is a status check, never a
long, paid batch. Writing takes ``--write``.

A film the model DECLINES — it does not know it well enough, even after looking
it up on the web — is set aside and not attempted again for
``watch_guide.DECLINE_DAYS``, so a run does not pay to be declined a second
time. Naming it with ``--film`` tries it regardless. ``GUIDES_DECLINED`` says
how many are set aside; ``GUIDES_MISSING`` still counts every canon film with
no guide, those included.

Safe to re-run and safe to interrupt: a film that already has a guide is
skipped, and each guide is stored the moment it is written, so a run that dies
part-way has lost nothing and the next run carries on from there.
"""

import contextlib
import signal

from django.core.management.base import BaseCommand, CommandError

from ai import watch_guide
from ai.models import Orchestration
from catalog.models import Film
from ops.models import Log

_SOURCE = "write_watch_guides"


class Command(BaseCommand):
    help = (
        "Write Watch Guides for canon films that have none. With no flags it "
        "only reports how many are missing; pass --write to write them."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--write",
            action="store_true",
            help="Actually write guides (each one is a paid model call).",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=0,
            help="Write at most this many this run (0 = all that are missing).",
        )
        parser.add_argument(
            "--workers",
            type=int,
            default=watch_guide.DEFAULT_WORKERS,
            help="How many films to write at once.",
        )
        parser.add_argument(
            "--film",
            type=int,
            action="append",
            default=[],
            metavar="TMDB_ID",
            help="Only this film (repeatable). Tried even if the model declined "
            "it before. Need not be missing a guide if --force is given.",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Rewrite guides that already exist. Requires --film, so a "
            "whole canon of edited guides cannot be overwritten by accident.",
        )

    def handle(self, *args, **opts):
        force = opts["force"]
        if force and not opts["film"]:
            raise CommandError("--force needs --film: name the films to rewrite.")

        films = watch_guide.canon_films()
        if opts["film"]:
            # Named films are tried whatever was remembered about them.
            films = Film.objects.filter(tmdb_id__in=opts["film"])
            todo = films if force else watch_guide.films_without_guides(films)
        else:
            todo = watch_guide.films_to_write(films)
        todo = todo.order_by("title", "pk")

        if not opts["write"]:
            self._count_only(films, named=bool(opts["film"]))
            return

        pks = list(todo.values_list("pk", flat=True))
        if opts["limit"] and opts["limit"] > 0:
            pks = pks[: opts["limit"]]
        if not pks:
            self._nothing_to_write()
            return

        # Checked before the run row exists, so a missing key is one clear
        # message and not an empty run in the log.
        try:
            watch_guide.configuration()
        except watch_guide.GuideError as exc:
            self._record(Log.Result.ERROR, str(exc))
            raise CommandError(str(exc)) from exc

        orch = Orchestration.objects.create(
            kind=Orchestration.Kind.WATCH_GUIDE,
            status=Orchestration.Status.CURATING,
            description=f"Watch Guide backfill: {len(pks)} film(s)",
        )

        def progress(done, total, result):
            mark = {"written": "ok  ", "skipped": "skip", "failed": "FAIL"}.get(
                result["outcome"], "stop"
            )
            line = f"  [{done}/{total}] {mark} {result['title']}"
            if result["outcome"] == "failed":
                line += f" — {result.get('error', '')}"
                self.stderr.write(line)
            else:
                self.stdout.write(line)

        # A one-off dyno is stopped with SIGTERM, which Python would otherwise
        # act on silently: turn it into an interrupt so the run is closed off
        # properly and nothing queued is still sent to the model.
        def _terminate(signum, frame):
            raise KeyboardInterrupt

        previous = None
        with contextlib.suppress(ValueError):  # not the main thread (tests)
            previous = signal.signal(signal.SIGTERM, _terminate)

        try:
            out = watch_guide.write_many(
                pks,
                orch,
                workers=opts["workers"],
                force=force,
                on_done=progress,
            )
            still_missing = self._missing()
        except BaseException as exc:
            # Interrupted or broken mid-run. Every guide already written is
            # saved; say what is left, on the record and on the alert feed.
            left = self._missing()
            reason = "interrupted" if isinstance(exc, KeyboardInterrupt) else repr(exc)
            msg = f"Watch Guide backfill stopped early ({reason})."
            if left is not None:
                msg += f" {left} canon film(s) still have none."
                self.stdout.write(f"GUIDES_MISSING={left}")
            self._finish(orch, Orchestration.Status.FAILED, msg)
            self._record(Log.Result.ERROR, msg)
            self._notify("Watch Guide backfill stopped early", msg, orch)
            raise
        finally:
            if previous is not None:
                with contextlib.suppress(ValueError):
                    signal.signal(signal.SIGTERM, previous)

        written, failed = len(out["written"]), len(out["failed"])
        msg = self._summary(out, still_missing)

        self._finish(
            orch,
            Orchestration.Status.COMPLETED,
            "",
            {"written": written, "failed": failed, "missing": still_missing},
        )
        self.stdout.write(f"GUIDES_WRITTEN={written}")
        self.stdout.write(f"GUIDES_FAILED={failed}")
        self.stdout.write(f"GUIDES_DECLINED={self._set_aside()}")
        self.stdout.write(f"GUIDES_MISSING={still_missing}")
        self.stdout.write(self.style.SUCCESS(msg))
        self._record(Log.Result.WARNING if failed else Log.Result.SUCCESS, msg)
        if failed:
            sample = "; ".join(
                f"{r['title']}: {r.get('error', '')}" for r in out["failed"][:8]
            )
            self._notify(f"{failed} Watch Guide(s) could not be written", sample, orch)

    # ------------------------------------------------------------- helpers ---

    def _count_only(self, films, *, named):
        """The no-flags run: say what is missing and write nothing."""
        missing = watch_guide.films_without_guides(films).count()
        aside = 0 if named else watch_guide.films_set_aside(films).count()
        # Read these lines, never the exit code: `heroku run` always exits 0.
        self.stdout.write(f"GUIDES_MISSING={missing}")
        self.stdout.write(f"GUIDES_DECLINED={aside}")
        line = f"{missing} film(s) have no Watch Guide."
        if aside:
            line += (
                f" The model declined {aside} of them, which are set aside for "
                f"now. Pass --write to write the other {missing - aside}."
            )
        else:
            line += " Pass --write to write them."
        self.stdout.write(line)

    def _nothing_to_write(self):
        """A writing run with no film to attempt."""
        left, aside = self._missing() or 0, self._set_aside() or 0
        self.stdout.write("GUIDES_WRITTEN=0")
        self.stdout.write("GUIDES_FAILED=0")
        self.stdout.write(f"GUIDES_DECLINED={aside}")
        self.stdout.write(f"GUIDES_MISSING={left}")
        msg = "No film needed a Watch Guide."
        if aside:
            msg = (
                f"Nothing to write: the {aside} canon film(s) with no Watch "
                "Guide were declined by the model and are set aside."
            )
        self._record(Log.Result.SUCCESS, msg)

    def _summary(self, out, still_missing):
        """One sentence on what a writing run did, for the log and the screen."""
        failed = len(out["failed"])
        declined = sum(1 for r in out["failed"] if r.get("declined"))
        msg = f"Wrote {len(out['written'])} Watch Guide(s)"
        if out["skipped"]:
            msg += f"; {len(out['skipped'])} already had one"
        if failed - declined:
            msg += (
                f"; {failed - declined} could not be written (they will be "
                "retried next run)"
            )
        if declined:
            msg += (
                f"; the model declined {declined} even after a web search (set "
                f"aside for {watch_guide.DECLINE_DAYS} days)"
            )
        if out["stopped"]:
            msg += f"; {len(out['stopped'])} not attempted"
        msg += f". {still_missing} canon film(s) still have none."
        if out.get("gave_up"):
            msg += " Stopped early: the model could not be reached."
        return msg

    def _missing(self):
        """How many canon films have no guide — None if even that cannot be
        read (the database is the thing that failed)."""
        try:
            return watch_guide.films_without_guides(watch_guide.canon_films()).count()
        except Exception:
            return None

    def _set_aside(self):
        """How many canon films with no guide the model declined recently
        enough to be left alone — None if that cannot be read."""
        try:
            return watch_guide.films_set_aside(watch_guide.canon_films()).count()
        except Exception:
            return None

    def _finish(self, orch, status, error, result=None):
        orch.status = status
        orch.error = (error or "")[:2000]
        orch.result = result or {}
        with contextlib.suppress(Exception):
            orch.save(update_fields=["status", "error", "result", "updated_at"])

    def _record(self, result, message):
        """One ops.Log row per writing run, so the Jobs page shows a last run."""
        with contextlib.suppress(Exception):
            Log.objects.create(
                source=_SOURCE, result=result, message=(message or "")[:5000]
            )

    def _notify(self, title, message, orch):
        with contextlib.suppress(Exception):
            from ops.models import InfraNotification

            InfraNotification.push(
                title,
                message,
                source="watch_guide",
                level="warning",
                related_pk=orch.pk,
            )
