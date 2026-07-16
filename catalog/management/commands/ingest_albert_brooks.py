"""One-off content loader: ingest the Albert Brooks Auteur Collection's essential
works from TMDB and create their memberships (justification = the per-film
write-up). Idempotent — safe to re-run.
"""

import time

from django.core.management.base import BaseCommand, CommandError

from catalog import tmdb
from catalog.models import Collection, CollectionFilm

FILMS = [
    {"query": "Real Life", "year": 1979, "justification": "Albert Brooks’s directorial debut is a razor-sharp satire of documentary filmmaking and the American obsession with domestic authenticity, anticipating the corrosive nature of reality television by decades. By casting himself as a megalomaniacal director who actively destroys the family he is supposed to be objectively filming, Brooks effectively invented the modern mockumentary. The film's prescient understanding of media's corrupting influence gives it a lasting weight that transcends mere parody."},
    {"query": "Modern Romance", "year": 1981, "justification": "This pitiless study of male neurosis strips the romantic comedy of its flattering illusions to focus entirely on jealousy, emotional surveillance, and self-sabotage. Refusing to make its protagonist likable or his compulsions redemptive, the film stands as a rigorous, unsparing dissection of toxic attachment. Its reputation as a filmmakers' film is legendary, earning intense admiration from Stanley Kubrick, who reportedly cited it as the exact film about jealousy he had always wanted to make."},
    {"query": "Lost in America", "year": 1985, "justification": "Brooks turns the countercultural road movie into a brilliant, biting satire of Reagan-era affluence and the baby boomer fantasy of dropping out to find oneself. Following a yuppie couple who liquidate their assets only to immediately lose their \"nest egg\" in Las Vegas, the film ruthlessly punctures the myth of American spiritual tourism. It remains his most cleanly executed comic construction, standing as an enduring touchstone of perfectly modulated, anxiety-driven comedy."},
    {"query": "Defending Your Life", "year": 1991, "justification": "In his warmest and most formally ambitious work, Brooks reimagines the afterlife as a sprawling, bureaucratic purgatory where souls are put on trial to determine if they conquered their fears on Earth. This high-concept metaphysical comedy softens the edges of his usual abrasive persona without sacrificing his signature wit, resulting in a deeply humane exploration of human limitation. Its unique blend of existential philosophy and romantic comedy has cemented its status as both a durable cult object and a visionary cinematic achievement."},
]


class Command(BaseCommand):
    help = "Ingest the Albert Brooks collection's films from TMDB (one-off)."

    def handle(self, *args, **options):
        try:
            collection = Collection.objects.get(
                lens__slug="auteurs", slug="albert_brooks"
            )
        except Collection.DoesNotExist:
            raise CommandError("Albert Brooks collection not found.")

        self._ingest(collection, FILMS)

        total = collection.memberships.count()
        self.stdout.write(self.style.SUCCESS(
            f"Albert Brooks: {total} membership(s)."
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
