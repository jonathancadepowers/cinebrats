"""Verify the scoring three-way invariant per user and (optionally) heal drift.

For each user checks:  Σ(ledger points_delta)  ==  live score  ==  UserScore cache.

Reports any divergence. With ``--fix`` it repairs the cache to the live score and
appends a ``reconcile`` ledger event closing the gap, so history stays complete.
This is the backstop for the concurrency window described in CLAUDE.md → Scoring.
"""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Sum

from scoring.models import ScoreEvent, ScoreEventItem, UserScore
from scoring.scoring import _seen_ids, catalog_index, user_totals

_Q = Decimal("0.0001")


def _dec(x):
    return Decimal(str(x)).quantize(_Q)


class Command(BaseCommand):
    help = (
        "Check Σ ledger deltas == live score == UserScore per user; --fix heals drift."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--fix",
            action="store_true",
            help="Repair the cache and append a reconcile event for drifted users.",
        )
        parser.add_argument(
            "--tolerance",
            type=float,
            default=0.0005,
            help="Max allowed |difference| before flagging (default 0.0005).",
        )

    def handle(self, *args, **options):
        User = get_user_model()
        fix = options["fix"]
        tol = Decimal(str(options["tolerance"]))
        idx = catalog_index()
        checked = drifted = 0

        for user in User.objects.all().iterator():
            checked += 1
            live = _dec(user_totals(user, idx, _seen_ids(user))["score"])
            ledger = _dec(
                ScoreEventItem.objects.filter(user=user).aggregate(
                    s=Sum("points_delta")
                )["s"]
                or 0
            )
            try:
                cache = _dec(user.score.total_score)
            except UserScore.DoesNotExist:
                cache = None

            issues = []
            if abs(live - ledger) > tol:
                issues.append(f"ledger {ledger} != live {live}")
            if cache is not None and abs(cache - live) > tol:
                issues.append(f"cache {cache} != live {live}")
            if not issues:
                continue

            drifted += 1
            self.stdout.write(f"DRIFT {user}: " + "; ".join(issues))
            if fix:
                with transaction.atomic():
                    UserScore.objects.update_or_create(
                        user=user, defaults={"total_score": live}
                    )
                    gap = live - ledger
                    if abs(gap) > tol:
                        ev = ScoreEvent.objects.create(
                            kind=ScoreEvent.Kind.RECONCILE,
                            actor=None,
                            detail={"reason": "reconciliation sweep"},
                        )
                        ScoreEventItem.objects.create(
                            event=ev,
                            user=user,
                            points_delta=gap,
                            total_after=live,
                            created_at=ev.created_at,
                        )

        style = self.style.SUCCESS if drifted == 0 else self.style.WARNING
        note = " (repaired)" if fix and drifted else ""
        self.stdout.write(style(f"Checked {checked} user(s); {drifted} drifted{note}."))
