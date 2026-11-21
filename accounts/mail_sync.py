"""The score-moved notification (piece 5 of docs/growth/letterboxd-flow.md).

When a scheduled Letterboxd sync logs films the member did not log here
themselves and their score rises, they hear about it twice:

* a toast on their next visit ("Synced 3 films from Letterboxd. +4.12."), an
  ``accounts.SyncNotice`` that stays until dismissed and adds up runs that
  land before then;
* an email, at most one a day (``User.sync_email_sent_at``), under the same
  ``User.email_opt_out`` switch as the goals email: the films that came over
  with their points, the new score, each goal that moved or finished, and one
  film to watch next from the top goal. Every site link carries
  ``?ref=email-sync``.

A film already logged here that the sync only re-rated is a merge, not news,
and is never counted: only ``SyncResult.logged`` is. The first sync at
connect is the member's history arriving, not news either, so only the
scheduled job (``letterboxd_sync.sync_connection``) calls ``notify``.
"""

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.template.loader import render_to_string
from django.utils import timezone

from catalog.models import Film

from .mail_goals import deliver, film_row, footer, preheader, site_link
from .models import Goal, SyncNotice, UserFilm

REF = "email-sync"
ONCE_A_DAY = timedelta(hours=24)
CENT = Decimal("0.01")


def _toast(user, films, points):
    notice = SyncNotice.objects.filter(user=user, acknowledged_at__isnull=True).first()
    if notice is None:
        SyncNotice.objects.create(user=user, films=films, points=points)
        return
    notice.films += films
    notice.points += points
    notice.save(update_fields=["films", "points"])


def _goal_lines(user, idx, seen, film_ids):
    """Each goal a synced film was in: how many films it has left, or that it
    is finished (with the way to its badge)."""
    out = []
    for g in (
        Goal.objects.filter(user=user).select_related("collection").order_by("slot")
    ):
        films = idx["coll_films"].get(g.collection_id, set())
        if not films & set(film_ids):
            continue
        left = len(films - seen)
        out.append(
            {
                "name": g.collection.name,
                "left": left,
                "url": site_link(f"/c/{g.collection.slug}/", REF),
                "badge_url": site_link(f"/{user.profile_slug}/#badges", REF),
            }
        )
    return out


def _next_film(user, idx, seen):
    """The most valuable unseen film of the first goal with films left."""
    for g in (
        Goal.objects.filter(user=user).select_related("collection").order_by("slot")
    ):
        unseen = idx["coll_films"].get(g.collection_id, set()) - seen
        if unseen:
            film = min(
                Film.objects.filter(id__in=unseen),
                key=lambda f: (-idx["value"].get(f.id, 0.0), f.release_date, f.id),
            )
            return film_row(film, g.collection.name, idx, REF)
    return None


@dataclass
class Gains:
    """What a run did to the score, read from the ledger: each film's points
    and each collection-completion bonus, every one rounded to the cent FIRST,
    so the lines an email lists always add up to the total it prints."""

    films: dict = field(default_factory=dict)  # Film id -> Decimal
    bonuses: dict = field(default_factory=dict)  # Collection id -> Decimal

    @property
    def total(self):
        lines = [*self.films.values(), *self.bonuses.values()]
        return sum((_cents(v) for v in lines), CENT * 0)


def _cents(value):
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


def gains_since(user, since):
    """The ledger items a sync wrote for ``user`` from ``since`` on: the film
    logs and the collections they completed (scoring.ScoreEventItem)."""
    from scoring.models import ScoreEvent, ScoreEventItem

    kinds = (ScoreEvent.Kind.FILM_LOGGED, ScoreEvent.Kind.COLLECTION_COMPLETED)
    gains = Gains()
    rows = ScoreEventItem.objects.filter(
        user=user, created_at__gte=since, event__kind__in=kinds
    ).values_list(
        "event__kind", "event__film_id", "event__collection_id", "points_delta"
    )
    for kind, film_id, coll_id, points in rows:
        cents = _cents(points)
        if kind == ScoreEvent.Kind.FILM_LOGGED and film_id:
            gains.films[film_id] = gains.films.get(film_id, CENT * 0) + cents
        elif coll_id:
            gains.bonuses[coll_id] = gains.bonuses.get(coll_id, CENT * 0) + cents
    return gains


def build(user, film_ids, gains, score):
    """The email for a sync that logged ``film_ids`` with ``gains`` (from the
    ledger), leaving the score at ``score``: ``{subject, html, text,
    unsubscribe_url}``. Only films that scored are listed; the rest are a
    count, since the subject says the score went up."""
    from catalog.models import Collection
    from scoring.scoring import fmt_points, get_canon_index

    idx = get_canon_index()
    seen = set(UserFilm.objects.filter(user=user).values_list("film_id", flat=True))
    scored = {fid: _cents(pts) for fid, pts in gains.films.items() if _cents(pts) > 0}
    films = [
        {
            "title": f.title,
            "year": f.release_date.year,
            "points": fmt_points(scored[f.id]),
            "url": site_link(f"/f/{f.tmdb_id}/", REF),
        }
        for f in Film.objects.filter(id__in=scored).order_by("release_date", "title")
    ]
    names = dict(
        Collection.objects.filter(id__in=gains.bonuses).values_list("id", "name")
    )
    bonuses = [
        {"name": names.get(cid, ""), "points": fmt_points(pts)}
        for cid, pts in sorted(
            gains.bonuses.items(), key=lambda kv: names.get(kv[0], "")
        )
        if pts > 0
    ]
    others = len(set(film_ids)) - len(films)
    total = fmt_points(gains.total)
    page_url = site_link(f"/{user.profile_slug}/#canon", REF)
    ctx = {
        "username": user.profile_slug,
        "score": {
            "before": "Your Cinephilia Score is now ",
            "num": fmt_points(score),
            "after": f", up {total}.",
        },
        "page_url": page_url,
        "home_url": site_link("/", REF),
        "films": films,
        "bonuses": bonuses,
        "others": others,
        "goals": _goal_lines(user, idx, seen, film_ids),
        "next": _next_film(user, idx, seen),
        "preheader": preheader([f["title"] for f in films], "from your Letterboxd."),
        **footer(
            user,
            REF,
            "You get this when films you log on Letterboxd raise your Cinephilia Score.",
        ),
    }
    return {
        "subject": f"Your score went up: +{total}",
        "html": render_to_string("email/sync.html", ctx),
        "text": render_to_string("email/sync.txt", ctx),
        "unsubscribe_url": ctx["unsubscribe_url"],
    }


def notify(user, film_ids, gains, score, now=None):
    """After a scheduled sync: the toast, and the email when one is allowed.
    Nothing when no film was logged or the score did not rise. ``gains`` is
    the run's ledger (``gains_since``); ``score`` the score it left."""
    if not film_ids or gains.total <= 0:
        return
    now = now or timezone.now()
    _toast(user, len(film_ids), float(gains.total))
    if user.email_opt_out or not user.email:
        return
    if user.sync_email_sent_at and now - user.sync_email_sent_at < ONCE_A_DAY:
        return
    built = build(user, film_ids, gains, score)
    deliver(
        user, built["subject"], built["text"], built["html"], built["unsubscribe_url"]
    )
    user.sync_email_sent_at = now
    user.save(update_fields=["sync_email_sent_at"])
