"""Report in-flight collection builds — the deploy safety gate.

Collection builds run in-process on a web-dyno thread (no worker/queue), so any
restart of that dyno — a deploy, or a ``heroku config:set`` — kills a build
mid-run. This command lets the deploy pipeline refuse to ship while a build is
actually running: it exits non-zero (``CommandError``) when a genuinely-active
build exists, and 0 when the coast is clear.

It first reaps stalled builds so a long-dead zombie (e.g. one a *previous*
restart already killed, still sitting in a non-terminal status) can't block a
deploy forever — only builds whose worker thread is still alive count.
"""

from django.core.management.base import BaseCommand, CommandError

from ai.models import Orchestration
from ai.pipeline import _NON_TERMINAL_STATUSES, reap_stalled_builds


class Command(BaseCommand):
    help = (
        "Exit non-zero if a collection build is actively running (deploy gate). "
        "Stalled/zombie builds are reaped first so only live builds block."
    )

    def handle(self, *args, **options):
        reaped = reap_stalled_builds()
        if reaped:
            self.stderr.write(f"Reaped {reaped} stalled build(s) before checking.")

        active = list(
            Orchestration.objects.filter(
                kind=Orchestration.Kind.COLLECTION_BUILD,
                status__in=_NON_TERMINAL_STATUSES,
            ).order_by("pk")
        )
        if not active:
            self.stdout.write("No active collection builds — safe to deploy.")
            return

        lines = "\n".join(
            f"  • Build #{o.pk}: {o.status} (updated {o.updated_at:%Y-%m-%d %H:%M:%SZ})"
            for o in active
        )
        raise CommandError(
            f"{len(active)} collection build(s) in flight — a deploy would restart "
            f"the dyno and kill them:\n{lines}\n"
            "Wait for them to finish (or cancel them) before deploying."
        )
