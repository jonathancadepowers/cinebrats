"""One-off content loader: ingest the French New Wave Collection's films from
TMDB and create their memberships (with justifications). Idempotent — safe to
re-run. Temporary until film ingestion has a proper UI.
"""

import time

from django.core.management.base import BaseCommand, CommandError

from catalog import tmdb
from catalog.models import Collection, CollectionFilm

FILMS = [
    {"query": "The 400 Blows", "year": 1959, "justification": "The emotional founding text of the movement. Truffaut transformed his own volatile youth into a tender, unsentimental portrait of delinquent boyhood that made cinema feel as though it were discovering itself in real time. Eschewing studio artifice for the tactile reality of Parisian streets, the film culminates in one of the most famous and emotionally liberating freeze-frames in history—a literal arrest of time that announced a new era of visual expression."},
    {"query": "Hiroshima mon amour", "year": 1959, "justification": "If Truffaut brought the streets to the screen, Resnais delivered the intellectual thunderclap of the Left Bank. Working from Marguerite Duras’s incisive script, the film fractures time, memory, and trauma across the geographies of wartime France and postwar Japan. Its radical use of associative montage and essayistic voiceover proved that the New Wave was not merely a triumph of youthful spontaneity, but a profound restructuring of modernist narrative architecture."},
    {"query": "Breathless", "year": 1960, "justification": "The ultimate manifesto film. Godard took a threadbare B-movie plot and weaponized it against classical Hollywood grammar. By deploying aggressive jump cuts, breaking the fourth wall, and capturing Raoul Coutard’s restless, wheelchair-bound cinematography on the fly, Breathless made traditional continuity editing look like a cage. It remains an unparalleled explosion of pop-art cool and structural iconoclasm."},
    {"query": "Shoot the Piano Player", "year": 1960, "justification": "Truffaut’s most mischievous and formally elastic work. A dizzying deconstruction of the American film noir, the picture effortlessly ricochets between existential melancholy, slapstick comedy, and genuine tragedy. It stands as the quintessential example of the New Wave’s magpie relationship with Hollywood genres—lovingly paying homage to American cinema while gleefully tearing up its rulebook."},
    {"query": "Les Bonnes Femmes", "year": 1960, "justification": "While Chabrol’s debut Le Beau Serge holds the historical title of the first New Wave feature, Les Bonnes Femmes is his undisputed artistic masterpiece of the era. Tracking the mundane lives and tragic romantic fantasies of four Parisian shopgirls, Chabrol strips away the glamorous mythos of the city. His cold, brilliant lens blends street-level social observation with a biting critique of male predation and bourgeois complacency, offering a tonal darkness that balances the exuberance of his peers."},
    {"query": "Last Year at Marienbad", "year": 1961, "justification": "The high-modernist outer limit of the movement. Resnais’ hypnotic, tracking-shot labyrinth through a baroque grand hotel represents the ultimate war on narrative certainty. It reduces cinema to pure form: a crystalline puzzle of shifting temporalities, unreliable memories, and geometric spaces. It is a monumental reminder that the Left Bank's radicalism was as much formalist and philosophical as it was political."},
    {"query": "Cléo from 5 to 7", "year": 1962, "justification": "A flawless masterpiece of temporal elasticity and female subjectivity. Varda tracks a pop singer traversing Paris in near-real-time while awaiting a crucial cancer diagnosis. Merging documentary precision with profound existential dread, Varda maps the physical geography of the city onto her protagonist's internal awakening, shifting Cléo from an object to be looked at into an active, observing subject."},
    {"query": "Vivre sa vie", "year": 1962, "justification": "Godard’s most disciplined and devastating early work. Told in twelve distinct, Brechtian tableaux, the film charts a young woman’s slide into prostitution. Anchored by Anna Karina's iconic, emotionally translucent performance and an unyielding structural rigor, the film functions as a clinical yet deeply moving sociological X-ray of commercialization, language, and human autonomy."},
    {"query": "La Jetée", "year": 1962, "justification": "A film constructed almost entirely from still photographs, yet it stands as one of the most influential cinematic achievements ever made. Marker, the Left Bank’s resident essayist and time-traveler, crafts a poetic, 28-minute sci-fi narrative about memory, post-apocalyptic ruin, and desire. It is a stunning conceptual victory that proves the New Wave's ethos wasn't tethered to specific camera movements, but to a radical reinvention of how images generate meaning."},
    {"query": "Contempt", "year": 1963, "justification": "The New Wave operating inside the belly of the beast. Backed by international capital, filmed in stunning CinemaScope at Cinecittà and Capri, and starring Brigitte Bardot, Contempt is a tragic, sun-drenched autopsy of a marriage and the film industry itself. Backed by Georges Delerue’s agonizingly beautiful score, Godard pitilessly analyzes the collision between artistic purity, classical myth, and the corrupting rot of commercial cinema."},
    {"query": "Pierrot le Fou", "year": 1965, "justification": "The technicolor explosion of late-peak New Wave before its ultimate splintering. A lovers-on-the-run narrative starring Jean-Paul Belmondo and Anna Karina, the film quickly dissolves its pulp plot into a chaotic, primary-colored tapestry of political anger, literary quotation, and comic-strip violence. It is the movement's great \"freedom curdles into apocalypse\" film—exhilarating, desperate, and entirely unchained from convention."},
    {"query": "My Night at Maud's", "year": 1969, "justification": "Though arriving at the close of the decade, Rohmer’s breakthrough film is the vital, sophisticated realization of the Cahiers intellectual tradition. Centered on an intense, overnight snowbound conversation about Pascal’s wager, Catholicism, and fidelity, Rohmer demonstrates that ideological debate can be as thrilling as any Hollywood chase sequence. It is a work of absolute formal clarity where ethics become the ultimate mise-en-scène."},
]

HONORABLE_MENTIONS = [
    {"query": "Le Beau Serge", "year": 1958, "justification": "Universally recognized as the starting gun of the movement due to its independent financing model and provincial location shooting. However, its bleak realism functions more as an intriguing historical prologue than an artistic high-water mark, ultimately surpassed by the stylistic sophistication of Chabrol's subsequent work."},
    {"query": "Paris Belongs to Us", "year": 1961, "justification": "A rough, paranoid, independent debut that beautifully encapsulates the conspiratorial, bohemian mood of the early Cahiers circle. While historically vital, its narrative execution is notoriously loose and uneven, serving primarily as a fascinator for the sprawling masterpieces Rivette would construct in the 1970s."},
    {"query": "Lola", "year": 1961, "justification": "A romantic, visually exquisite Left Bank-adjacent debut that exists in a gorgeous state of grace between street realism and Hollywood myth. It was narrowly excluded to avoid diluting the collection's focus, as Demy's singular, operatic emotionalism eventually pulled him into an entirely separate stylistic universe."},
    {"query": "Adieu Philippine", "year": 1962, "justification": "Perhaps the most overlooked artifact of the era, capturing the lived weather, chaotic energy, and anxieties of French youth on the brink of the Algerian War. While it represents the New Wave at its breeziest and most spontaneous, it lacks the rigorous formal architecture that elevates the core twelve into the pantheon of world cinema."},
]


class Command(BaseCommand):
    help = "Ingest the French New Wave collection's films from TMDB (one-off)."

    def handle(self, *args, **options):
        try:
            collection = Collection.objects.get(
                lens__slug="movements", slug="french-new-wave"
            )
        except Collection.DoesNotExist:
            raise CommandError("French New Wave collection not found.")

        self._ingest(collection, FILMS, honorable=False)
        self._ingest(collection, HONORABLE_MENTIONS, honorable=True)

        total = collection.memberships.count()
        hm = collection.memberships.filter(is_honorable_mention=True).count()
        self.stdout.write(self.style.SUCCESS(
            f"French New Wave: {total} membership(s) — {total - hm} films, {hm} honorable mentions."
        ))

    def _ingest(self, collection, entries, honorable):
        for entry in entries:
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
                f"{mark} [{tag}] {film.title} ({film.release_date}) tmdb={film.tmdb_id}"
            )
            time.sleep(0.15)
