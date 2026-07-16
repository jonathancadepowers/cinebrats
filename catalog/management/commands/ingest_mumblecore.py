"""One-off content loader: ingest the Mumblecore Collection's films from TMDB
and create their memberships (with justifications). Idempotent."""

import time

from django.core.management.base import BaseCommand, CommandError

from catalog import tmdb
from catalog.models import Collection, CollectionFilm

FILMS = [
    {"query": "Funny Ha Ha", "year": 2002, "justification": "The undisputed origin point of the movement, Bujalski’s debut is more than just a historical artifact; it is a meticulously crafted template. Shot on 16mm, it captures the stuttering, evasive social dynamics of recent graduates navigating temp jobs and unrequited crushes. Its brilliance lies in how it frames social anxiety and the fear of commitment as a quiet, existential dread. It remains the movement's most essential text."},
    {"query": "Mutual Appreciation", "year": 2005, "justification": "If Funny Ha Ha established the grammar, Bujalski’s black-and-white follow-up perfected the poetry. Centered on an indie musician adrift in Brooklyn, the film's dramatic tension relies entirely on sidestepped attractions and unfinished sentences. It is the movement at its most aesthetically sophisticated, proving that a film where \"nothing happens\" can be suffocatingly eventful."},
    {"query": "The Puffy Chair", "year": 2005, "justification": "The film that proved mumblecore could actually play to a crowd. The Duplass brothers infused the movement’s cramped, lo-fi aesthetic with a recognizable comedic engine—a road trip to retrieve an eBay recliner. Beneath its accessible surface, however, lies a brutal, emotionally accurate autopsy of a failing relationship, cementing the Duplass ethos of prioritizing emotional truth over technical polish."},
    {"query": "Hannah Takes the Stairs", "year": 2007, "justification": "The purest expression of mumblecore's incestuous, cast-shares-one-apartment collaborative spirit. Starring a young Greta Gerwig alongside Bujalski and Mark Duplass, the film is an entirely improvised exploration of fleeting infatuations and workplace boredom. It captures the raw, unfiltered essence of Swanberg’s digital-intimacy project, anchored by Gerwig’s ability to give emotional shape to the narrative slackness."},
    {"query": "Quiet City", "year": 2007, "justification": "Mumblecore’s gentlest and most visually lyrical achievement. Katz brings a moody, atmospheric beauty to a painfully simple premise: a stranded young woman and a stranger killing time in Brooklyn. It eschews the abrasive awkwardness of its peers for a tender, Before Sunrise-esque melancholy, finding profound cinematic weight in the hesitant connections between two lonely people."},
    {"query": "Yeast", "year": 2008, "justification": "A necessary, jagged counterpoint to the movement's predominantly male-centric, softly romantic catalog. Bronstein’s film is an abrasive, confrontational, and deeply funny exploration of toxic female friendship. Shot with an unapologetic DIY roughness, it injects a vital, volatile energy into the mumblecore canon, proving the form could harbor genuine hostility as well as passive aggression."},
    {"query": "Medicine for Melancholy", "year": 2008, "justification": "A crucial expansion of the movement's boundaries. Jenkins utilizes the standard mumblecore architecture—a low-budget, walk-and-talk, post-hookup two-hander—but broadens its thematic payload. By situating his characters' romantic drift within the context of gentrification, class, and Black identity in San Francisco, Jenkins proved that the movement's intimate scale could tackle systemic cultural displacement."},
    {"query": "Humpday", "year": 2009, "justification": "The film that successfully pushed mumblecore toward the mainstream without sacrificing its improvisational soul. Shelton brings a sharp narrative hook—two straight male friends dare each other to film a gay porn scene for an art festival—to dissect the fragile limits of male friendship, heteronormativity, and liberal posturing. It is fiercely funny, astutely observed, and features a vital female authorial voice dissecting male ego."},
    {"query": "Tiny Furniture", "year": 2010, "justification": "The movement’s twilight masterpiece and a cultural landmark that signaled its transition into the mainstream. While tighter and more self-consciously authored than early Bujalski or Swanberg, Dunham's debut remains strictly mumblecore in its DNA: shot on a Canon 7D, starring her real family, and focused squarely on \"boomerang generation\" stasis. It is a cruel, brilliant house of mirrors that serves as the perfect endpoint to the mumblecore era."},
]

HONORABLE_MENTIONS = [
    {"query": "Frances Ha", "year": 2012, "justification": "Often cited as the ultimate mumblecore film, it is more accurately the movement's mainstream afterlife. With a $3 million budget, tight scripting, and polished homage to the French New Wave, Noah Baumbach and Greta Gerwig’s masterpiece is a brilliant post-mumblecore evolution, but too professionally mounted to fit the core criteria."},
    {"query": "Computer Chess", "year": 2013, "justification": "Canonically revered and directed by the movement’s founder, Andrew Bujalski. However, as a formally experimental period comedy about 1980s software programmers, it entirely abandons the contemporary twentysomething social-drift requirement. A great film in the wrong category."},
    {"query": "Nights and Weekends", "year": 2008, "justification": "A raw, intimate distillation of a collapsing long-distance relationship directed by Joe Swanberg and Greta Gerwig. While excellent and fully on-criteria, it operates on the same frequency as Hannah Takes the Stairs, which remains the more essential text of the Swanberg/Gerwig collaboration."},
    {"query": "Dance Party USA", "year": 2006, "justification": "Aaron Katz's darker, morally charged entry about youth and accountability is a superb piece of lo-fi cinema. Ultimately, Quiet City stands as Katz's undeniable masterpiece and the better representative of his unique, poetic visual style within the movement."},
]


class Command(BaseCommand):
    help = "Ingest the Mumblecore collection's films from TMDB (one-off)."

    def handle(self, *args, **options):
        try:
            collection = Collection.objects.get(
                lens__slug="movements", slug="mumblecore"
            )
        except Collection.DoesNotExist:
            raise CommandError("Mumblecore collection not found.")

        self._ingest(collection, FILMS, honorable=False)
        self._ingest(collection, HONORABLE_MENTIONS, honorable=True)

        total = collection.memberships.count()
        hm = collection.memberships.filter(is_honorable_mention=True).count()
        self.stdout.write(self.style.SUCCESS(
            f"Mumblecore: {total} membership(s) — {total - hm} films, {hm} honorable mentions."
        ))

    def _ingest(self, collection, entries, honorable):
        for entry in entries:
            if entry.get("tmdb_id"):
                film, created = tmdb.sync_film(entry["tmdb_id"])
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
                film, created = tmdb.sync_film(chosen["id"])

            CollectionFilm.objects.update_or_create(
                collection=collection,
                film=film,
                defaults={
                    "justification": entry["justification"],
                    "is_honorable_mention": honorable,
                },
            )
            tag = "HM" if honorable else "  "
            mark = "+" if created else "="
            self.stdout.write(
                f"{mark} [{tag}] {film.title} ({film.release_date}) — {film.director} — tmdb={film.tmdb_id}"
            )
            time.sleep(0.15)
