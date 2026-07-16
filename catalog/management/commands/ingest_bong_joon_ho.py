"""One-off content loader: ingest the Bong Joon-ho Auteur Collection's essential
works from TMDB and create their memberships (justification = the per-film
write-up). Idempotent — safe to re-run.

Any entry may include an explicit "tmdb_id" to bypass search when the title is
ambiguous (e.g. "The Host", "Mother").
"""

import time

from django.core.management.base import BaseCommand, CommandError

from catalog import tmdb
from catalog.models import Collection, CollectionFilm

FILMS = [
    {"query": "Memories of Murder", "year": 2003, "justification": "A masterclass in tonal control, this procedural uses the pursuit of an elusive serial killer to expose the incompetence and brutality of a nation under military dictatorship. Its seamless shifts from slapstick comedy to suffocating dread reinvented the modern crime thriller, leaving an unmistakable imprint on the genre internationally."},
    {"query": "The Host", "year": 2006, "justification": "Masquerading as a creature feature, this wildly inventive blockbuster smuggles a devastating critique of imperialism and government ineptitude into a deeply felt family melodrama. It proved that genre spectacle could be both culturally specific and politically unruly, fundamentally shifting expectations for what a popular global blockbuster could achieve."},
    {"query": "Mother", "year": 2009, "justification": "Bong strips his sprawling social critiques down to a razor-sharp, intimate tragedy exploring the terrifying extremes of maternal devotion. Anchored by a towering central performance, this pitch-black subversion of the murder mystery showcases the director's command of moral ambiguity at its most exacting and unforgiving."},
    {"query": "Snowpiercer", "year": 2013, "justification": "This English-language debut successfully translated the director's signature blend of class warfare and genre mutation onto a massive scale without sanding down his cinematic eccentricities. The film's claustrophobic, train-as-world metaphor provided a defining modern template for dystopian sci-fi, significantly influencing how filmmakers stage inequality within speculative fiction."},
    {"query": "Parasite", "year": 2019, "justification": "The ultimate synthesis of Bong's career-long obsessions, this architectural marvel begins as a razor-sharp farce of class infiltration before mutating into a devastating tragedy. Its flawless formal execution and historic awards sweep—including the Palme d'Or and Best Picture—permanently shattered the commercial and cultural ceiling for non-English-language cinema."},
]


class Command(BaseCommand):
    help = "Ingest the Bong Joon-ho collection's films from TMDB (one-off)."

    def handle(self, *args, **options):
        try:
            collection = Collection.objects.get(
                lens__slug="auteurs", slug="bong_joon-ho"
            )
        except Collection.DoesNotExist:
            raise CommandError("Bong Joon-ho collection not found.")

        self._ingest(collection, FILMS)

        total = collection.memberships.count()
        self.stdout.write(self.style.SUCCESS(
            f"Bong Joon-ho: {total} membership(s)."
        ))

    def _ingest(self, collection, entries):
        for entry in entries:
            if entry.get("tmdb_id"):
                chosen_id = entry["tmdb_id"]
            else:
                results = tmdb.search_movie(entry["query"], year=entry["year"])
                chosen = next(
                    (r for r in results if (r.get("release_date") or "")[:4] == str(entry["year"])),
                    results[0] if results else None,
                )
                if not chosen:
                    self.stdout.write(self.style.ERROR(
                        f"NOT FOUND: {entry['query']} ({entry['year']})"
                    ))
                    continue
                chosen_id = chosen["id"]

            film, created = tmdb.sync_film(chosen_id)
            CollectionFilm.objects.update_or_create(
                collection=collection,
                film=film,
                defaults={
                    "justification": entry["justification"],
                    "is_honorable_mention": False,
                },
            )
            mark = "+" if created else "="
            self.stdout.write(
                f"{mark} {film.title} ({film.release_date}) — {film.director or '???'} — {film.country or '???'} tmdb={film.tmdb_id}"
            )
            time.sleep(0.15)
