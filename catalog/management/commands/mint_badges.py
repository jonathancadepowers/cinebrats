"""Mint the shareable expert badge for collections.

Badges are normally kept current automatically (``Collection.save`` on create,
``scoring.mutations`` on any membership change). Run this to backfill after a
bulk import, or with ``--all`` to force a re-mint of every collection — which is
what you want after changing the badge design itself.
"""

from django.core.management.base import BaseCommand, CommandError

from catalog.badge import mint, stale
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

        parser.add_argument(
            "--check",
            action="store_true",
            help="Change nothing: list every badge whose art does not match "
            "its collection's films, and exit non-zero if there are any.",
        )

    def handle(self, *args, **opts):
        if opts.get("check"):
            rows = stale()
            for c, printed, actual in rows:
                shown = "no art" if printed is None else f"prints {printed}"
                self.stdout.write(f"  {c.name}: {shown}, has {actual}")
            # Read this line, never the exit code: `heroku run` always exits 0.
            self.stdout.write(f"STALE_BADGES={len(rows)}")
            if rows:
                raise CommandError(f"{len(rows)} badge(s) out of date.")
            return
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
