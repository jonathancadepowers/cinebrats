import re
from urllib.parse import quote_plus

from django.db import models
from django.utils import timezone
from django.utils.text import slugify


def _unique_slug(model, name, *, lens=None, exclude_pk=None, fallback="item"):
    """A URL-safe slug derived from ``name``, made unique (globally, or within a
    ``lens`` when given) by suffixing -2, -3, … Slugs are internal plumbing now
    (anchors, mosaic seed), auto-minted on create so the admin never edits them."""
    base = slugify(name) or fallback
    slug, n = base, 2
    while True:
        qs = model.objects.filter(slug=slug)
        if lens is not None:
            qs = qs.filter(lens=lens)
        if exclude_pk is not None:
            qs = qs.exclude(pk=exclude_pk)
        if not qs.exists():
            return slug
        slug, n = f"{base}-{n}", n + 1


class Lens(models.Model):
    """A top-level category — one of the fixed ways to ask about a film.

    The set of Lenses (Movements, Auteurs, Lists) is fixed editorially, not
    enforced in the schema. (Genres and Periods were retired — some lookup dicts
    in ``catalog/views.py`` still carry harmless ``genres``/``periods`` keys that
    simply go unused.) Code references a Lens by ``slug``, never by a hard-coded
    id. ``description`` holds the formal definition plus the user-facing question
    (e.g. "Who made it?").
    """

    name = models.TextField(unique=True)
    slug = models.SlugField(unique=True)
    description = models.TextField()

    @property
    def singular(self):
        """The Lens name as one item — "Movement", "Auteur", "List". Lens names
        are stored plural because they title a set; a chip labelling a single
        collection needs the singular."""
        return self.name[:-1] if self.name.endswith("s") else self.name

    class Meta:
        verbose_name_plural = "lenses"

    def save(self, *args, **kwargs):
        if not self.slug:  # auto-mint on create; never regenerate (it's a stable key)
            self.slug = _unique_slug(
                Lens, self.name, exclude_pk=self.pk, fallback="lens"
            )
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Collection(models.Model):
    """An individual instance within a Lens (e.g. "Giallo", "French New Wave").

    Belongs to exactly one Lens. ``name`` and ``slug`` are unique *within* a
    Lens, so topics may recur across Lenses (a Movement and a List can share a
    name). URLs are Lens-scoped, e.g. /movements/french-new-wave/.
    """

    lens = models.ForeignKey(
        Lens,
        on_delete=models.PROTECT,
        related_name="collections",
    )
    name = models.TextField()
    # Globally unique (not just per-Lens): each Collection has its own address
    # in the canon drill-in (#/c/<slug>), so the slug must resolve to exactly
    # one collection.
    slug = models.SlugField(unique=True)
    description = models.TextField()
    # A crisp 1-2 sentence summary for cards/lists (the full ``description`` is
    # the long-form editorial copy).
    short_description = models.TextField(blank=True, default="")

    # Curated external source references — a list of ``{"name": ..., "url": ...}``
    # (e.g. the polls/publications a List aggregates). Rendered as the "Sources"
    # block; kept out of ``description`` so it stays structured and editable.
    sources = models.JSONField(default=list, blank=True)

    # Abstract color-grid mosaic art (a complete standalone SVG), minted once at
    # creation from the slug (see ``save`` and ``catalog.mosaic``) and stored
    # here — never regenerated on read.
    icon_svg = models.TextField(blank=True, default="")

    # The shareable "expert" badge a member earns by completing this collection
    # (a complete standalone SVG). Minted once at creation from the collection's
    # own facts (see ``save`` and ``catalog.badge``) and stored here, so an editor
    # can hand-tune a badge in /admin without it being overwritten on read.
    badge_svg = models.TextField(blank=True, default="")

    # The single all-time "greatest films" spine List. At most one collection may
    # have this set (enforced below); scoring gives spine membership a premium.
    is_spine = models.BooleanField(default=False)

    # When this collection was first added to the site (UTC, presentation-only —
    # never a scoring input). Backfilled for pre-existing rows from their earliest
    # film membership (see migration), falling back to the migration time.
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    def save(self, *args, **kwargs):
        # Auto-mint the slug from the name on create (globally unique — it's the
        # collection's own drill-in address, #/c/<slug>, and the older #<slug>
        # anchor on the member page's Canon tab); never regenerate an existing one. Slugs are
        # internal — the admin no longer edits them.
        if not self.slug:
            self.slug = _unique_slug(
                Collection,
                self.name,
                exclude_pk=self.pk,
                fallback="collection",
            )
        # Mint the mosaic once, when a collection first gets a slug and has no
        # art yet. Idempotent: once stored, never regenerated.
        if self.slug and not self.icon_svg:
            from .mosaic import generate

            self.icon_svg = generate(self.slug)
        creating = self._state.adding
        super().save(*args, **kwargs)
        # The expert badge prints the collection's film list, so it can only be
        # minted once the row exists (films are attached after create). Later
        # membership changes re-mint it via scoring.mutations — the single
        # editorial write path — so the art never goes stale.
        if creating and not self.badge_svg:
            from .badge import mint

            mint(self)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["lens", "slug"], name="unique_collection_slug_per_lens"
            ),
            models.UniqueConstraint(
                fields=["lens", "name"], name="unique_collection_name_per_lens"
            ),
            # At most one spine collection across the whole catalog.
            models.UniqueConstraint(
                fields=["is_spine"],
                condition=models.Q(is_spine=True),
                name="single_spine_collection",
            ),
        ]

    def __str__(self):
        return self.name


# How many stills fill the Watch Guide's image row.
BACKDROP_ROW = 4
_TMDB_IMAGE_PATH = re.compile(r"^/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|webp|svg)$")


# The canon holds FEATURE films only. A film is a feature at this many minutes
# or more; anything known to run shorter is a short and may not join a
# collection. One line for the whole site: the search filter uses it too.
FEATURE_MINUTES = 41


class ShortFilmError(ValueError):
    """A short film was offered to a collection. The message is safe to show
    an editor."""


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
    # TMDB original-language title (e.g. the French title for a French film).
    alternate_title = models.TextField(blank=True, null=True)
    # TMDB director name(s) from credits, comma-separated.
    director = models.TextField(blank=True, null=True)
    # TMDB production country/countries (country of origin), comma-separated.
    country = models.TextField(blank=True, null=True)
    release_date = models.DateField()
    poster_path = models.TextField(null=True, blank=True)
    tmdb_synced_at = models.DateTimeField()
    # External refs: Wikidata QID, and Rotten Tomatoes slug (e.g. 'm/<slug>').
    wikidata_id = models.TextField(blank=True, null=True)
    rt_slug = models.TextField(blank=True, null=True)
    # TMDB plot synopsis (the `overview` field). Always captured on sync; not
    # surfaced in the UI yet.
    overview = models.TextField(blank=True, default="")

    # A film a community campaign orphaned (its last membership was removed). It is
    # KEPT — never deleted — so ``UserFilm`` ratings survive and its PK stays stable
    # for a later re-add. But it's out of the canon: excluded from scoring, counts,
    # and every browse surface. Cleared when a campaign re-adds it to a collection.
    # (See docs/campaigns-plan.md §8.) Films must never be deleted; an *unflagged*
    # orphan is an integrity alert, not a normal state.
    orphaned_via_campaign = models.BooleanField(default=False, db_index=True)

    # True once the film has EVER belonged to a collection; never cleared. It is
    # what lets the orphan alert tell "lost its place in the canon" (an alert)
    # from "was never in it" (any film a member searched for, logged or put in
    # a Track — thousands of them, all legitimate). Set by ``CollectionFilm.save``.
    ever_in_canon = models.BooleanField(default=False, db_index=True)
    # TMDB image paths for this film's best text-free backdrops, best first (see
    # ``catalog.tmdb.pick_backdrops``). Part of the refreshable TMDB cache, like
    # ``poster_path``. NULL means "never asked" — which is how the backfill finds
    # the films still to fetch — while an empty list means TMDB has none.
    backdrops = models.JSONField(null=True, blank=True, default=None)
    # Running time in minutes, as TMDB gives it. NULL means not known — never
    # asked, or TMDB has none — which is NOT evidence of a short.
    runtime = models.PositiveSmallIntegerField(null=True, blank=True)

    @property
    def reviews_url(self):
        """Rotten Tomatoes top-critics reviews if we have a slug, else RT search."""
        if self.rt_slug:
            return f"https://www.rottentomatoes.com/{self.rt_slug}/reviews/top-critics"
        query = f"{self.title} {self.release_date.year}"
        return f"https://www.rottentomatoes.com/search?search={quote_plus(query)}"

    @property
    def poster_url(self):
        """TMDB-hotlinked poster URL (w185), or '' if none."""
        if not self.poster_path:
            return ""
        return f"https://image.tmdb.org/t/p/w185{self.poster_path}"

    def _backdrop_urls(self):
        paths = self.backdrops if isinstance(self.backdrops, list) else []
        # A TMDB file path is "/<name>.<ext>" and nothing else; anything that
        # could point the image at another host or carry a query is dropped.
        return [
            f"https://image.tmdb.org/t/p/w780{p}"
            for p in paths
            if isinstance(p, str) and _TMDB_IMAGE_PATH.match(p)
        ]

    @property
    def is_short(self):
        """True when the film is KNOWN to run under feature length. A film
        whose running time is unknown is not called a short."""
        return bool(self.runtime) and self.runtime < FEATURE_MINUTES

    @property
    def backdrop_row(self):
        """The stills for the Watch Guide's image row — exactly
        ``BACKDROP_ROW`` of them, or none at all. A film with too few to fill
        the row shows no row: three images and a gap reads as something broken.
        """
        urls = self._backdrop_urls()
        return urls[:BACKDROP_ROW] if len(urls) >= BACKDROP_ROW else []

    @property
    def backdrop_spares(self):
        """The stills kept beyond the row, for the page to fall back on when
        TMDB no longer serves one of the four."""
        urls = self._backdrop_urls()
        return urls[BACKDROP_ROW:] if len(urls) >= BACKDROP_ROW else []

    @property
    def tmdb_url(self):
        """The film's page on TMDB (credits, details)."""
        return f"https://www.themoviedb.org/movie/{self.tmdb_id}"

    def _youtube_search_url(self, keyword):
        parts = [self.title]
        if self.director:
            parts.append(self.director)
        parts += [str(self.release_date.year), keyword]
        return f"https://www.youtube.com/results?search_query={quote_plus(' '.join(parts))}"

    @property
    def trailer_search_url(self):
        """A YouTube search for the film's trailer (title + director + year)."""
        return self._youtube_search_url("trailer")

    @property
    def analysis_search_url(self):
        """A YouTube search for analysis of the film (title + director + year)."""
        return self._youtube_search_url("analysis")

    @property
    def watch_url(self):
        """TMDB's watch page for the film (JustWatch-powered providers)."""
        return f"https://www.themoviedb.org/movie/{self.tmdb_id}/watch"

    def __str__(self):
        return f"{self.title} ({self.release_date.year})"


class CollectionFilm(models.Model):
    """One membership: a film belongs to a collection.

    This join table is the source of truth for centrality — a film's
    membership count is simply how many rows it has here. ``justification`` is
    an optional 2-4 sentence note on why this film belongs in THIS collection.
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
    justification = models.TextField(null=True, blank=True)
    # When this membership was created (UTC). Timestamps editorial changes so
    # score events have a native creation time. Added post-launch; pre-existing
    # rows backfill to the migration time.
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    # Provenance: True when a community campaign added this membership.
    # ``added_via_campaign_ref`` holds that campaign's pk — a loose id, not a FK, so
    # low-level ``catalog`` doesn't depend on the ``campaigns`` app.
    added_via_campaign = models.BooleanField(default=False)
    added_via_campaign_ref = models.IntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["collection", "film"], name="unique_film_per_collection"
            ),
        ]

    def save(self, *args, **kwargs):
        adding = self._state.adding
        # The one door every membership comes through (the scoring service,
        # the collection build, a campaign): the canon holds features only.
        # Only on the way IN — a membership that exists stays editable, and a
        # film found to be a short later is `check_canon_films`' to report.
        if adding and self.film.is_short:
            raise ShortFilmError(
                f"“{self.film.title}” runs {self.film.runtime} minutes. The "
                "canon holds feature films only "
                f"({FEATURE_MINUTES} minutes or longer)."
            )
        super().save(*args, **kwargs)
        if adding:
            Film.objects.filter(pk=self.film_id, ever_in_canon=False).update(
                ever_in_canon=True
            )

    def __str__(self):
        return f"{self.film} in {self.collection}"


class HeroImage(models.Model):
    """An admin-uploaded banner image for the marketing homepage's hero frame.

    Uploaded through the staff console; each active row joins the built-in
    ``HERO_MEDIA`` stills in the random per-load rotation. Only the image is
    required — ``credit``/``alt`` are optional editorial/accessibility text and
    ``focus`` is the CSS ``object-position`` used to frame the crop.
    """

    image = models.ImageField(upload_to="hero/")
    # Overlaid credit line, e.g. "The Cabinet of Dr. Caligari · 1920".
    credit = models.CharField(max_length=200, blank=True, default="")
    # Alt text for screen readers (falls back to the credit when blank).
    alt = models.CharField(max_length=300, blank=True, default="")
    # CSS object-position for framing (e.g. "32% 26%"); centered by default.
    focus = models.CharField(max_length=20, default="50% 50%")
    # Hex color for the overlaid credit line, chosen via a color picker in the
    # console. Blank falls back to the homepage's default dim cream.
    credit_color = models.CharField(max_length=7, blank=True, default="#f4efe6")
    # Provenance: where the image was sourced (a link) — an internal rights
    # record, never shown on the public page. Required by the upload form; stored
    # blank-able so the column migrates cleanly onto existing rows.
    source_url = models.URLField(max_length=500, blank=True, default="")
    # Inactive rows stay uploaded but drop out of the homepage rotation.
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.credit or self.image.name


class WatchGuide(models.Model):
    """The written part of a film's Watch Guide: The Case (why the film earns
    your time) and The Briefing (the context it assumes you have).

    One per FILM, not per membership — a film sits in many collections and is
    written about once. Each section is a list of ``{"lead": ..., "text": ...}``
    points: a short claim and the sentence or two behind it, both plain text.
    Written by ``ai.watch_guide`` (when a collection is built, or by the
    ``write_watch_guides`` backfill) and editable afterwards; nothing rewrites a
    guide that already exists unless asked to.

    ``film`` is PROTECT for the reason Tracks' is: films are never deleted, and
    this makes that structural.
    """

    film = models.OneToOneField(
        Film, on_delete=models.PROTECT, related_name="watch_guide"
    )
    case = models.JSONField(default=list, blank=True)
    briefing = models.JSONField(default=list, blank=True)
    # Which model wrote it ("Google (gemini-…)"), for the record. Blank for a
    # guide written or wholly rewritten by hand.
    written_by = models.CharField(max_length=120, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Watch Guide: {self.film.title}"

    def points(self, section):
        """``section``'s points as ``(lead, text)`` pairs, skipping anything
        malformed — the stored JSON is hand-editable."""
        value = getattr(self, section, None)
        if not isinstance(value, list):
            return []
        return [
            (str(p["lead"]), str(p["text"]))
            for p in value
            if isinstance(p, dict) and p.get("lead") and p.get("text")
        ]


class WatchGuideDecline(models.Model):
    """A film the model would not write a Watch Guide for — it said it does not
    know the film well enough, and said so again after looking it up on the web.

    Remembered so the film is not sent, paid for and declined again on every
    run: ``ai.watch_guide`` leaves it alone until the decline has aged out
    (``ai.watch_guide.DECLINE_DAYS``), by which time a newer model may know it.
    Deleting the row has the film tried again on the next run; writing its
    guide removes the row.

    Only a DECLINE is kept here. A call that failed or a reply that was
    malformed says nothing about the film and is simply tried again.
    """

    film = models.OneToOneField(
        Film, on_delete=models.PROTECT, related_name="watch_guide_decline"
    )
    # The model's own sentence saying why.
    reason = models.TextField(blank=True, default="")
    declined_at = models.DateTimeField(default=timezone.now)

    def __str__(self):
        return f"Watch Guide declined: {self.film.title}"
