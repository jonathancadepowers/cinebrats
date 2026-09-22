"""Tracks — member-made groupings of films (CineBrats' answer to Letterboxd lists).

A Track is a user's own list: a title, a description, and 1..n films. Unlike a
Collection (editorial canon), a Track is personal and its films need NOT be in
the canon — any film at all qualifies.

Two things to know about how this interacts with the rest of the app:

* **Tracks never touch scoring.** The score is computed from ``collection_films``;
  ``track_films`` is a different table entirely, so nothing a member puts in a
  Track can move their Cinephilia Score. That's structural, not a rule to
  remember.
* **A Track keeps a film out of the orphan alert.** We never delete films, and a
  film in zero collections is normally an integrity alert — but a film that's in
  somebody's Track is legitimately here, so ``unflagged_orphan_film_ids`` skips
  it (see scoring/mutations.py).
"""

from django.conf import settings
from django.db import models
from django.utils import timezone

from catalog.models import Film, _unique_slug


class Track(models.Model):
    """One member's list of films."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="tracks",
    )
    title = models.CharField(max_length=120)
    description = models.TextField(blank=True, default="")
    # Globally unique — a Track gets its own page at /t/<slug>/. Auto-minted from
    # the title on create and NEVER regenerated (it's the permalink), same rule as
    # Lens/Collection slugs.
    slug = models.SlugField(unique=True)

    # A small Lucide glyph the member picks for this track (see tracks.icons).
    # Seeded at random on create so a new track looks distinct straight away.
    icon = models.CharField(max_length=32, blank=True, default="")

    # When true the member has deliberately ORDERED the films (a ranked list, "my
    # top 25 noirs"), so TrackFilm.position is meaningful and rendered as 1..N.
    # When false the Track is just a bag of films and position is only a stable
    # tiebreak for display.
    is_ranked = models.BooleanField(default=False)

    is_public = models.BooleanField(default=True)
    # An optional ceiling the member sets for THIS track ("my top 25 noirs"), on
    # top of the site-wide track_max_films cap. NULL means no limit and is the
    # default — a track only has a ceiling if its owner asked for one. Enforced
    # in tracks.services.add_film, never as a DB constraint (it is a row-count
    # rule, same reasoning as the per-user caps).
    max_films = models.PositiveIntegerField(null=True, blank=True, default=None)
    # Display preferences for the owner's own view of this track — presentation
    # only; the underlying description/notes are never lost by hiding them.
    hide_description = models.BooleanField(default=False)
    # Notes start hidden: most lists are just a list, and a column of empty
    # "Add a note..." fields on every row reads as unfinished. A member who
    # wants them turns them on in the track's settings.
    hide_notes = models.BooleanField(default=True)
    # Where this track sits in the member's own top-down order, which they set
    # by dragging the collapsed tracks around. A STORED display-order column,
    # normally forbidden — allowed here on the same grounds as TrackFilm.position
    # and campaigns.CampaignReason.position: the order is the member's arbitrary
    # choice and follows from no natural key, so there is nothing to derive it
    # from. Newest-first stays the tiebreak, so a brand-new track (position 0,
    # like every other untouched one) still appears at the top.
    position = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["position", "-created_at", "-id"]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["user", "position"]),
        ]

    def __str__(self):
        return self.title

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = _unique_slug(
                Track, self.title, exclude_pk=self.pk, fallback="track"
            )
        if not self.icon:
            from .icons import pick_for

            self.icon = pick_for(self.slug)
        super().save(*args, **kwargs)

    @property
    def film_count(self):
        return self.entries.count()


class TrackFilm(models.Model):
    """One film's membership in a Track.

    ``position`` is a STORED display-order column. That is normally forbidden
    (ordering is a presentation concern), but this is the same sanctioned case as
    ``campaigns.CampaignReason.position``: the order is the member's own arbitrary
    editorial choice and is derivable from no natural key — the only way to keep
    "Jaws above Alien" is to store it.
    """

    track = models.ForeignKey(Track, on_delete=models.CASCADE, related_name="entries")
    # PROTECT, never CASCADE: films are never deleted (their ratings must survive
    # and the PK must stay stable), so a Track must not be able to take one down.
    film = models.ForeignKey(
        Film, on_delete=models.PROTECT, related_name="track_memberships"
    )
    position = models.PositiveIntegerField(default=0)
    # Optional "why this film is here" — the member's own note, scoped to this
    # film IN THIS TRACK (the track belongs to one user, so the note is already
    # per-user; the same film in another track carries its own note).
    note = models.CharField(max_length=280, blank=True, default="")
    # A tick-box the owner can flip on a film without removing it from the track
    # — a checklist marker ("done with this one"), NOT a deletion and NOT a
    # "seen" log. Watching a film is still recorded by accounts.UserFilm; this
    # is purely the member's own bookkeeping within the track.
    checked = models.BooleanField(default=False)
    added_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["track", "film"], name="unique_film_per_track"
            ),
        ]
        indexes = [models.Index(fields=["track", "position"])]

    def __str__(self):
        return f"{self.track.title}: {self.film.title}"
