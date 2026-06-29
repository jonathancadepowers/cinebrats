from django.db import models


class Lens(models.Model):
    """A top-level category — one of the five fixed ways to ask about a film.

    The set of Lenses (Genres, Movements, Periods, Auteurs, Lists) is fixed
    editorially, not enforced in the schema. Code references a Lens by ``slug``,
    never by a hard-coded id. ``description`` holds the formal definition plus
    the user-facing question (e.g. "What kind is it?").
    """

    name = models.TextField(unique=True)
    slug = models.SlugField(unique=True)
    description = models.TextField()

    class Meta:
        verbose_name_plural = "lenses"

    def __str__(self):
        return self.name


class Collection(models.Model):
    """An individual instance within a Lens (e.g. "Giallo", "French New Wave").

    Belongs to exactly one Lens. ``name`` and ``slug`` are unique *within* a
    Lens, so topics may recur across Lenses (a Genre and a List can share a
    name). URLs are Lens-scoped, e.g. /genres/giallo/.
    """

    lens = models.ForeignKey(
        Lens,
        on_delete=models.PROTECT,
        related_name="collections",
    )
    name = models.TextField()
    slug = models.SlugField()
    description = models.TextField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["lens", "slug"], name="unique_collection_slug_per_lens"
            ),
            models.UniqueConstraint(
                fields=["lens", "name"], name="unique_collection_name_per_lens"
            ),
        ]

    def __str__(self):
        return self.name


class Film(models.Model):
    """A film, sourced exclusively from TMDB.

    TMDB-sourced fields (``title``, ``release_date``, ``poster_path``) are a
    refreshable cache, never the system of record; ``tmdb_synced_at`` tracks
    freshness for the 6-month retention rule. ``tmdb_id`` is the durable
    external pointer (unique, never the PK). A film with no TMDB ``release_date``
    must hard-fail at ingestion, not be saved with a guess.
    """

    tmdb_id = models.IntegerField(unique=True)
    title = models.TextField()
    release_date = models.DateField()
    poster_path = models.TextField(null=True, blank=True)
    tmdb_synced_at = models.DateTimeField()

    def __str__(self):
        return f"{self.title} ({self.release_date.year})"


class CollectionFilm(models.Model):
    """One membership: a film belongs to a collection.

    This join table is the source of truth for centrality — a film's
    membership count is simply how many rows it has here. ``description`` is an
    optional, membership-level note (why this film matters to THIS collection).
    """

    collection = models.ForeignKey(
        Collection,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    film = models.ForeignKey(
        Film,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    description = models.TextField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["collection", "film"], name="unique_film_per_collection"
            ),
        ]

    def __str__(self):
        return f"{self.film} in {self.collection}"
