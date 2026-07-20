"""Rebuild the ``UserScore`` cache for every user from the live tables.

This is the source-of-truth repair for the score cache (see CLAUDE.md → Scoring).
The cache exists so ranked reads — the leaderboard and the profile's percentile /
tier standing — can query every user's score cheaply instead of recomputing across
all users on each request.

Idempotent: safe to run repeatedly (and on a skipped/duplicate schedule). Run it
after bulk editorial changes, on suspected drift, or on a nightly schedule
(Heroku Scheduler) to keep percentiles fresh.
"""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from scoring.models import UserScore
from scoring.scoring import _seen_ids, catalog_index, user_totals

_Q = Decimal("0.0001")


def _dec(x):
    return Decimal(str(x)).quantize(_Q)


class Command(BaseCommand):
    help = "Recompute the cached Cinephilia Score (UserScore) for every user."

    def handle(self, *args, **options):
        User = get_user_model()
        idx = catalog_index()   # shared catalog snapshot — computed once
        count = 0
        for user in User.objects.all().iterator():
            seen = _seen_ids(user)
            t = user_totals(user, idx, seen)
            UserScore.objects.update_or_create(
                user=user,
                defaults={
                    "total_score": _dec(t["score"]),
                    "film_points": _dec(t["film_points"]),
                    "bonus_points": _dec(t["completion_points"]),
                    # raw total of ALL films seen (collection-agnostic tally)
                    "films_count": len(seen),
                    "collections_completed": t["collections_completed"],
                },
            )
            count += 1
        self.stdout.write(self.style.SUCCESS(f"Recomputed {count} user score(s)."))
