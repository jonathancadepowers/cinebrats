"""Orphan-film integrity check — the canon-integrity detector + deploy gate.

We **never delete films** (a film's ``UserFilm`` ratings must survive, and its PK
must stay stable so a campaign can re-add it later). So this command no longer
prunes anything — it *reports*. A campaign-orphaned film is flagged
``orphaned_via_campaign`` and is a normal, expected state (kept, excluded from the
canon). An **unflagged** orphan — a film in zero collections that isn't flagged
(e.g. left behind by a collection delete) — is an integrity alert an admin should
resolve by re-adding it to a collection. See docs/campaigns-plan.md §8.

Modes:
  (default)   list unflagged orphans; exit 0.
  --check     list unflagged orphans; exit NON-ZERO if any exist. The deploy gate
              (run against prod so a deploy surfaces drift).

(The legacy ``--dry-run`` flag is accepted as a no-op alias of the default, since
nothing is ever mutated now.)
"""

from django.core.management.base import BaseCommand, CommandError

from scoring.mutations import unflagged_orphan_film_ids


class Command(BaseCommand):
    help = (
        "Report films that belong to no collection and aren't flagged "
        "orphaned_via_campaign (integrity alert). Never deletes. --check exits "
        "non-zero if any exist (deploy gate)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--check",
            action="store_true",
            help="Exit non-zero if any unflagged orphan exists. No changes.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="No-op alias of the default (nothing is ever mutated).",
        )

    def handle(self, *args, **options):
        orphans = unflagged_orphan_film_ids()
        n = len(orphans)

        if not n:
            self.stdout.write("No unflagged orphan films — the canon is clean.")
            return

        listing = "\n".join(f"  • #{fid}: {title}" for fid, title in orphans)
        self.stdout.write(f"{n} unflagged orphan film(s) found:\n{listing}")

        if options["check"]:
            raise CommandError(
                f"{n} film(s) belong to no collection and aren't flagged "
                "orphaned_via_campaign. Re-add each to a collection to resolve; "
                "films are never deleted."
            )
