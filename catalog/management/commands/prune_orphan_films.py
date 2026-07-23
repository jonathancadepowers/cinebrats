"""Prune orphan films — the canon-integrity repair + deploy check.

A film that belongs to zero collections is not part of the canon and must not
exist (CLAUDE.md). Orphans can appear if memberships are removed outside the
scoring service layer. This command finds them and — routed through
``scoring.mutations.prune_orphan_films`` — deletes them while keeping the score
cache + ledger consistent for any user who'd logged one.

Modes:
  (default)   delete orphans and re-score affected users.
  --dry-run   list orphans; make no changes; exit 0.
  --check     list orphans; make no changes; exit NON-ZERO if any exist. This is
              the deploy gate — run against prod so a deploy surfaces drift.
"""

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count

from catalog.models import Film


class Command(BaseCommand):
    help = (
        "Delete films that belong to no collection (canon-integrity repair). "
        "--check reports only and exits non-zero if any orphan exists (deploy gate)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--check",
            action="store_true",
            help="Report only; exit non-zero if any orphan exists. No changes.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be pruned; make no changes; exit 0.",
        )

    def handle(self, *args, **options):
        orphans = list(
            Film.objects.annotate(_n=Count("memberships"))
            .filter(_n=0)
            .order_by("title")
            .values_list("id", "title")
        )
        n = len(orphans)

        if not n:
            self.stdout.write("No orphan films — the canon is clean.")
            return

        listing = "\n".join(f"  • #{fid}: {title}" for fid, title in orphans)

        if options["check"]:
            # Deploy gate: surface + fail. Report to stdout, then error out non-zero.
            self.stdout.write(f"{n} orphan film(s) found:\n{listing}")
            raise CommandError(
                f"{n} orphan film(s) belong to no collection. Run "
                "'python manage.py prune_orphan_films' to remove them."
            )

        if options["dry_run"]:
            self.stdout.write(f"Would prune {n} orphan film(s):\n{listing}")
            return

        # Route the delete through the scoring service so any user who'd logged an
        # orphan is re-scored (cache + ledger + live stay consistent).
        from scoring.mutations import prune_orphan_films as _prune

        deleted, event = _prune()
        msg = f"Pruned {deleted} orphan film(s):\n{listing}"
        if event is not None:
            msg += f"\nRe-scored affected users under RECONCILE event #{event.pk}."
        self.stdout.write(msg)
