"""Mint the shareable expert badge for collections.

Badges are normally kept current automatically (``Collection.save`` on create,
``scoring.mutations`` on any membership change). Run this to backfill after a
bulk import, or with ``--all`` to force a re-mint of every collection — which is
what you want after changing the badge design itself.
"""

from django.core.management.base import BaseCommand

from catalog.badge import mint
from catalog.models import Collection


class Command(BaseCommand):
    help = "Mint (or re-mint) the shareable expert badge for collections."

    def add_arguments(self, parser):
        parser.add_argument(
            "--all",
            action="store_true",
            help="Re-mint every collection, not just those missing art.",
        )
        parser.add_argument(
            "--slug",
            help="Only mint this one collection.",
        )

    def handle(self, *args, **opts):
        qs = Collection.objects.select_related("lens")
        if opts.get("slug"):
            qs = qs.filter(slug=opts["slug"])
        elif not opts.get("all"):
            qs = qs.filter(badge_svg="")
        n = 0
        for c in qs:
            mint(c)
            n += 1
        self.stdout.write(self.style.SUCCESS(f"Minted {n} badge(s)."))
