"""One-off backfill: populate Film.country from TMDB production_countries for
films ingested before the field existed. Idempotent — safe to re-run. New
ingestions set country automatically via tmdb.sync_film.
"""

import time

from django.core.management.base import BaseCommand

from catalog import tmdb
from catalog.models import Film


class Command(BaseCommand):
    help = "Backfill Film.country from TMDB (one-off)."

    def handle(self, *args, **options):
        updated = 0
        for film in Film.objects.all().order_by("release_date"):
            data = tmdb.get_movie(film.tmdb_id)
            countries = [
                c["name"] for c in data.get("production_countries", []) if c.get("name")
            ]
            country = ", ".join(countries) or None
            if film.country != country:
                film.country = country
                film.save(update_fields=["country"])
                updated += 1
            self.stdout.write(
                f"{film.title} ({film.release_date.year}) — {country or '???'}"
            )
            time.sleep(0.1)
        self.stdout.write(
            self.style.SUCCESS(f"Backfilled country for {updated} film(s).")
        )
