"""Editorial voting.

Staff create reusable **Nominations** (candidate collections, each tied to a Lens
*type* — Movements / Auteurs / Lists) and organize them into monthly **Polls**
(voting rounds). Exactly one Poll is OPEN at a time — its nominations are the live
ballot; members cast **one vote per Lens type per Poll**. A Nomination can be
re-run across many months (many Polls). Closed Polls are the past rounds whose
winners show in "View Past Results".

Nothing here is derived from the catalog beyond the Lens FK — nominations are
deliberately decoupled from real Collections (staff create both separately).
"""

from datetime import timezone as dt_timezone

from django.conf import settings
from django.db import models
from django.utils import timezone

# Retired Lenses from the old five-lens design — the canon uses only Movements /
# Auteurs / Lists now, so voting never offers these as types.
RETIRED_LENS_SLUGS = ("genres", "periods")

# The Lens types the voting panel / results show, in display order.
PANEL_LENS_SLUGS = ("lists", "movements", "auteurs")


def month_start_for(dt):
    """The first day (a ``date``) of the UTC calendar month containing ``dt``."""
    return dt.astimezone(dt_timezone.utc).date().replace(day=1)


class Nomination(models.Model):
    """A reusable candidate collection members can vote to see added (staff-created
    only). A Nomination has no inherent open/closed state — it's votable **iff it's
    in the current open Poll**; it can be re-run across many months."""

    # The Lens type this nomination belongs to (Movements / Auteurs / Lists). A
    # real FK so a renamed Lens stays in sync; PROTECT so a Lens with live
    # nominations can't be deleted out from under them.
    type = models.ForeignKey(
        "catalog.Lens", on_delete=models.PROTECT, related_name="nominations"
    )
    name = models.CharField(max_length=200)
    # Two-sentence blurb (the "2 sentences" is enforced in the admin form).
    short_description = models.CharField(max_length=300)
    # Optional reference link an admin can attach (e.g. a source list or article).
    url = models.URLField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.name

    @property
    def vote_count(self):
        return self.votes.count()


class Poll(models.Model):
    """A monthly editorial voting round — the umbrella a month's nominations and
    votes live under, so a month's winners are queryable. A Nomination can belong
    to many Polls (re-run across months); a Poll holds many nominations. Exactly
    one Poll is OPEN at a time (opening one closes the others); the rest are the
    read-only past rounds shown in "View Past Results"."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"  # the live ballot; votes attach here
        CLOSED = "closed", "Closed"  # a past round; read-only, shown in results

    # First day of the UTC month this round covers (one poll per month).
    month = models.DateField(unique=True)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    nominations = models.ManyToManyField("Nomination", related_name="polls", blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-month"]

    def __str__(self):
        return self.label

    @property
    def label(self):
        return self.month.strftime("%B %Y")

    @property
    def is_open(self):
        return self.status == self.Status.OPEN

    @classmethod
    def current(cls):
        """The live poll (latest OPEN), or ``None`` if voting isn't open."""
        return cls.objects.filter(status=cls.Status.OPEN).order_by("-month").first()

    def results(self):
        """Per-Lens winner for this round: for each panel Lens with nominations
        in this poll, the top-voted one (counted **within this poll**), newest
        wording ``[{lens, nomination, nvotes}]`` in display order."""
        out = []
        for slug in PANEL_LENS_SLUGS:
            top = (
                self.nominations.filter(type__slug=slug)
                .annotate(
                    nvotes=models.Count("votes", filter=models.Q(votes__poll=self))
                )
                .order_by("-nvotes", "name")
                .select_related("type")
                .first()
            )
            if top:
                out.append({"lens": top.type, "nomination": top, "nvotes": top.nvotes})
        return out


class Vote(models.Model):
    """One member's vote — one per Lens type per Poll (i.e. per month)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="editorial_votes",
    )
    nomination = models.ForeignKey(
        Nomination, on_delete=models.CASCADE, related_name="votes"
    )
    # The monthly round this vote belongs to.
    poll = models.ForeignKey("Poll", on_delete=models.CASCADE, related_name="votes")
    # Lens type (denormalized from nomination.type at write time) so the
    # one-vote-per-type-per-poll rule is a DB constraint — you can back one
    # List, one Movement, and one Auteur each round.
    type = models.ForeignKey("catalog.Lens", on_delete=models.CASCADE, related_name="+")
    # First-of-month UTC date, kept in sync with ``poll.month`` (used by the
    # tracking-feed hooks for the event key/wording).
    month_start = models.DateField(db_index=True)
    voted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-voted_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "type", "poll"],
                name="uniq_editorial_vote_per_poll",
            ),
        ]

    def __str__(self):
        return f"{self.user_id} → {self.nomination_id} ({self.month_start})"
