"""One-off content loader: ingest the Roman Polanski Auteur Collection's essential
works from TMDB and create their memberships (justification = the per-film
write-up). Idempotent — safe to re-run.
"""

import time

from django.core.management.base import BaseCommand, CommandError

from catalog import tmdb
from catalog.models import Collection, CollectionFilm

FILMS = [
    {"query": "Knife in the Water", "year": 1962, "justification": "Polanski's debut established his mastery of psychological warfare and spatial tension within the claustrophobic confines of a small yacht. It introduced the cinematic vocabulary of confinement, sexual rivalry, and subtle humiliation that would come to define his entire body of work. The film's unnerving precision brought him immediate international acclaim and remains a masterclass in generating dread from interpersonal dynamics alone."},
    {"query": "Repulsion", "year": 1965, "justification": "A definitive text in subjective psychological horror that renders mental collapse almost entirely through distorted domestic space and oppressive sound design. Rather than relying on exposition, Polanski transforms a London apartment into a nightmarish extension of his protagonist's fracturing mind. Its suffocating interiority became foundational grammar for subsequent filmmakers exploring paranoia, isolation, and madness."},
    {"query": "Rosemary's Baby", "year": 1968, "justification": "This landmark film redefined the horror genre by anchoring unspeakable evil in the mundane realities of urban apartment life, modern medicine, and marital gaslighting. By weaponizing ambiguity, Polanski forces the audience to navigate a shifting landscape of paranoia where the supernatural feels chillingly plausible. Its legacy endures as the blueprint for psychological horror that prioritizes creeping dread and the violation of bodily autonomy over mere spectacle."},
    {"query": "Chinatown", "year": 1974, "justification": "A summit of 1970s American cinema that brilliantly reimagines the conventions of film noir to expose the inescapable, systemic corruption at the heart of the American dream. Its flawless structural precision and pervasive fatalism elevated the detective genre into a vehicle for profound modernist tragedy. The film's bleak, uncompromising vision and masterful visual storytelling remain a permanent reference point for directors and screenwriters alike."},
    {"query": "The Pianist", "year": 2002, "justification": "Polanski's mature reckoning with the Holocaust strips away heroic sentimentality in favor of a grueling, austere portrait of chance, attrition, and survival. Rooted in his own childhood trauma, the film adopts an unflinching, objective distance that makes the historical rupture all the more devastating. It stands as a monumental late-career achievement that grounds the director's lifelong preoccupation with persecution and victimhood in harrowing historical reality."},
]


class Command(BaseCommand):
    help = "Ingest the Roman Polanski collection's films from TMDB (one-off)."

    def handle(self, *args, **options):
        try:
            collection = Collection.objects.get(
                lens__slug="auteurs", slug="roman_polanski"
            )
        except Collection.DoesNotExist:
            raise CommandError("Roman Polanski collection not found.")

        self._ingest(collection, FILMS)

        total = collection.memberships.count()
        self.stdout.write(self.style.SUCCESS(
            f"Roman Polanski: {total} membership(s)."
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
