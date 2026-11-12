"""The single write path for everything that moves a score.

Every score-affecting mutation flows through one of these functions, which in a
single transaction: mutate state → compute the delta(s) against the canon index
→ append the ledger event(s) → update the affected users' ``UserScore`` cache.

Concurrency safety (see CLAUDE.md → Scoring):
  * **Per-user row lock** — each user's cache row is ``select_for_update``-locked
    before its item + total are written, so a user's own log and any editorial
    item for that same user can't interleave (fixes lost updates + keeps
    ``total_after`` monotonic). It locks one user, never the whole site.
  * **Self-correcting editorial deltas** — editorial fan-out writes
    ``correct new total − prior total``, not a blind bump, so a concurrent log is
    absorbed automatically.
  * **Reconciliation** (``reconcile_ledger``) is the backstop that detects and
    heals any residual drift.

The current score stays a pure function of state; this layer keeps the ledger and
cache in lockstep with it. If they ever diverge, the live compute wins and
``recompute_scores`` / ``reconcile_ledger`` repair the derived tables.
"""

import logging
from decimal import Decimal
from math import sqrt

from django.db import connection, transaction
from django.utils import timezone

from accounts.models import UserFilm
from catalog.models import Collection, CollectionFilm, Film

from .models import (
    CanonVersion,
    ScoreEvent,
    ScoreEventItem,
    ScoringWeightsVersion,
    UserScore,
)
from .scoring import (
    _completion_weight,
    bump_canon_version,
    catalog_index,
    get_canon_index,
    user_totals,
)

logger = logging.getLogger(__name__)

_Q = Decimal("0.0001")

# Sentinel: "caller said nothing, so use today". Distinct from an explicit None,
# which means "seen, but I don't remember when".
_TODAY = object()


def _dec(x):
    return Decimal(str(x)).quantize(_Q)


# --- canon reader/writer lock ---------------------------------------------------
# A user action takes a SHARE lock on the CanonVersion row; an editorial change
# takes an EXCLUSIVE lock. Effect: logs run concurrently with each other, but an
# editorial change is serialized against every in-flight log — so a log either
# fully precedes the editorial (and is caught by its candidate query) or fully
# follows it (and reads the post-bump index). That closes the log-during-fan-out
# race. Both sides take the canon lock FIRST (before any per-user lock) so the
# lock order is always canon → user, which can't deadlock.


def _lock_canon(mode):
    CanonVersion.objects.get_or_create(id=1)
    table = CanonVersion._meta.db_table
    with connection.cursor() as cur:
        cur.execute(f"SELECT version FROM {table} WHERE id = 1 FOR {mode}")


# --- low-level per-user ledger + cache writes (caller holds the transaction) ---


def _seen_ids(user_id):
    return set(
        UserFilm.objects.filter(user_id=user_id).values_list("film_id", flat=True)
    )


def _completed_bonuses(idx, seen):
    """{collection_id: completion_bonus_float} for every collection fully seen."""
    out = {}
    w = idx["weights"]
    for cid, size in idx["coll_size"].items():
        if size and idx["coll_films"][cid] <= seen:
            out[cid] = _completion_weight(
                w, idx["coll_lens"][cid], idx["coll_spine"][cid]
            ) * sqrt(size)
    return out


def _lock_prior_total(user_id):
    """Lock the user's cache row (creating a zero row if absent) and return its
    current total as Decimal. Serializes concurrent writes for THIS user."""
    UserScore.objects.get_or_create(user_id=user_id, defaults={"total_score": 0})
    row = UserScore.objects.select_for_update().get(pk=user_id)
    return row, row.total_score


def _append_item(event, user_id, delta, total_after):
    ScoreEventItem.objects.create(
        event=event,
        user_id=user_id,
        points_delta=_dec(delta),
        total_after=_dec(total_after),
        created_at=event.created_at,
    )


def _set_total(row, total):
    row.total_score = _dec(total)
    row.save(update_fields=["total_score", "updated_at"])


# --- user actions (synchronous) ------------------------------------------------


@transaction.atomic
def log_film(user, film, rating, watch_date=_TODAY):
    """Mark ``film`` seen for ``user`` at ``rating``. Emits a ``film_logged``
    event plus a separate ``collection_completed`` event for any collection this
    finishes. Re-logging an already-seen film only updates the rating (no score
    event). Returns the list of ScoreEvents written.

    ``watch_date`` is the day they actually saw it: the default is today (what
    every UI path assumes unless the member says otherwise) and ``None`` means
    "seen, but I don't remember when". It is only set when the row is CREATED —
    changing it afterwards goes through ``accounts.views.set_watch_date``, which
    is not a scoring event."""
    _lock_canon("SHARE")  # before the per-user lock (canon → user order)
    row, prior = _lock_prior_total(user.pk)
    idx = get_canon_index()
    seen_before = _seen_ids(user.pk)
    completed_before = set(_completed_bonuses(idx, seen_before))

    watch = timezone.localdate() if watch_date is _TODAY else watch_date
    _, created = UserFilm.objects.update_or_create(
        user=user,
        film=film,
        defaults={"rating": rating},
        create_defaults={"rating": rating, "watch_date": watch},
    )
    if not created:
        return []  # rating-only change — not a score event

    seen_after = seen_before | {film.id}
    completed_after = _completed_bonuses(idx, seen_after)
    running = float(prior)
    events = []

    film_value = idx["value"].get(film.id, idx["weights"].base_z)
    running += film_value
    ev = ScoreEvent.objects.create(
        kind=ScoreEvent.Kind.FILM_LOGGED,
        actor=user,
        film=film,
        weights_version_id=idx["weights"].version_id,
        detail={"film": film.title, "value": round(film_value, 4)},
    )
    _append_item(ev, user.pk, film_value, running)
    events.append(ev)

    for cid in completed_after.keys() - completed_before:
        bonus = completed_after[cid]
        running += bonus
        col = Collection.objects.filter(pk=cid).first()
        ev = ScoreEvent.objects.create(
            kind=ScoreEvent.Kind.COLLECTION_COMPLETED,
            actor=user,
            collection_id=cid,
            weights_version_id=idx["weights"].version_id,
            detail={"collection": col.name if col else "", "bonus": round(bonus, 4)},
        )
        _append_item(ev, user.pk, bonus, running)
        events.append(ev)

    _set_total(row, running)
    return events


@transaction.atomic
def unlog_film(user, film):
    """Remove ``user``'s log of ``film``. Emits ``film_unlogged`` plus a
    ``collection_uncompleted`` for any collection this breaks. No-op if not seen.
    Returns the ScoreEvents written."""
    _lock_canon("SHARE")
    row, prior = _lock_prior_total(user.pk)
    idx = get_canon_index()
    seen_before = _seen_ids(user.pk)
    if film.id not in seen_before:
        return []  # wasn't seen — nothing to do

    completed_before = _completed_bonuses(idx, seen_before)
    UserFilm.objects.filter(user=user, film=film).delete()
    seen_after = seen_before - {film.id}
    completed_after = set(_completed_bonuses(idx, seen_after))

    running = float(prior)
    events = []

    film_value = idx["value"].get(film.id, idx["weights"].base_z)
    running -= film_value
    ev = ScoreEvent.objects.create(
        kind=ScoreEvent.Kind.FILM_UNLOGGED,
        actor=user,
        film=film,
        weights_version_id=idx["weights"].version_id,
        detail={"film": film.title, "value": round(film_value, 4)},
    )
    _append_item(ev, user.pk, -film_value, running)
    events.append(ev)

    for cid in set(completed_before) - completed_after:
        bonus = completed_before[cid]
        running -= bonus
        col = Collection.objects.filter(pk=cid).first()
        ev = ScoreEvent.objects.create(
            kind=ScoreEvent.Kind.COLLECTION_UNCOMPLETED,
            actor=user,
            collection_id=cid,
            weights_version_id=idx["weights"].version_id,
            detail={"collection": col.name if col else "", "bonus": round(bonus, 4)},
        )
        _append_item(ev, user.pk, -bonus, running)
        events.append(ev)

    _set_total(row, running)
    return events


# --- editorial changes (fan out, self-correcting deltas) -----------------------


def _fan_out(event, idx, candidate_user_ids):
    """For each candidate user, recompute their correct total under ``idx`` and
    write the difference as a ledger item (skipping zero-impact users). Locks each
    user's row individually. Returns how many users were actually moved."""
    moved = 0
    for uid in sorted(set(candidate_user_ids)):
        seen = _seen_ids(uid)
        correct = user_totals_score(uid, idx, seen)
        row, prior = _lock_prior_total(uid)
        delta = _dec(correct) - prior
        if delta == 0:
            continue
        _append_item(event, uid, delta, correct)
        _set_total(row, correct)
        moved += 1
    return moved


def user_totals_score(user_id, idx, seen):
    """A user's correct total under ``idx`` (float). Thin wrapper so fan-out
    doesn't need a User instance."""
    from django.contrib.auth import get_user_model

    User = get_user_model()
    user = User(pk=user_id)  # user_totals only needs .pk-scoped queries via seen
    return user_totals(user, idx, seen)["score"]


def _remint_badge(collection):
    """Refresh the collection's shareable expert badge after a membership change
    (the art prints the film list). Best-effort: badge art must never be able to
    break an editorial write."""
    try:
        from catalog.badge import mint

        mint(collection)
    except Exception:
        logger.exception("Badge re-mint failed for collection %s", collection.pk)


@transaction.atomic
def add_membership(collection, film, actor=None):
    """Add ``film`` to ``collection`` (editorial). Raises the film's value for
    everyone who's seen it and re-scores completion for the collection. One
    ``membership_added`` event + a fan-out item per affected user."""
    _lock_canon("UPDATE")  # serialize against in-flight logs
    CollectionFilm.objects.get_or_create(collection=collection, film=film)
    bump_canon_version()
    idx = catalog_index()  # fresh (uncached) — reflects the new membership
    after_film_ids = list(
        CollectionFilm.objects.filter(collection=collection).values_list(
            "film_id", flat=True
        )
    )
    candidates = UserFilm.objects.filter(film_id__in=after_film_ids).values_list(
        "user_id", flat=True
    )
    event = ScoreEvent.objects.create(
        kind=ScoreEvent.Kind.MEMBERSHIP_ADDED,
        actor=actor,
        film=film,
        collection=collection,
        weights_version_id=idx["weights"].version_id,
        detail={"film": film.title, "collection": collection.name},
    )
    _fan_out(event, idx, candidates)
    _remint_badge(collection)
    return event


@transaction.atomic
def remove_membership(collection, film, actor=None):
    """Remove ``film`` from ``collection`` (editorial). Mirror of add: lowers the
    film's value for seen-users and can complete the collection for near-finishers."""
    _lock_canon("UPDATE")
    before_film_ids = list(
        CollectionFilm.objects.filter(collection=collection).values_list(
            "film_id", flat=True
        )
    )
    CollectionFilm.objects.filter(collection=collection, film=film).delete()
    bump_canon_version()
    idx = catalog_index()
    candidates = UserFilm.objects.filter(film_id__in=before_film_ids).values_list(
        "user_id", flat=True
    )
    event = ScoreEvent.objects.create(
        kind=ScoreEvent.Kind.MEMBERSHIP_REMOVED,
        actor=actor,
        film=film,
        collection=collection,
        weights_version_id=idx["weights"].version_id,
        detail={"film": film.title, "collection": collection.name},
    )
    _fan_out(event, idx, candidates)
    _remint_badge(collection)
    return event


@transaction.atomic
def delete_collection(collection, actor=None):
    """Delete a collection and all its memberships (editorial). Affects everyone
    who'd seen any of its films (values drop; completers lose the bonus). Films
    left in zero collections by this delete are **not** deleted — we never delete
    films (their ``UserFilm`` ratings are preserved). They remain as *unflagged*
    orphans that the integrity check surfaces for review (see docs/campaigns-plan.md
    §8); an admin resolves each by re-adding it to a collection."""
    _lock_canon("UPDATE")
    film_ids = list(
        CollectionFilm.objects.filter(collection=collection).values_list(
            "film_id", flat=True
        )
    )
    name = collection.name
    candidates = list(
        UserFilm.objects.filter(film_id__in=film_ids).values_list("user_id", flat=True)
    )
    CollectionFilm.objects.filter(collection=collection).delete()
    collection.delete()
    bump_canon_version()
    idx = catalog_index()
    event = ScoreEvent.objects.create(
        kind=ScoreEvent.Kind.COLLECTION_DELETED,
        actor=actor,
        weights_version_id=idx["weights"].version_id,
        detail={"collection": name},
    )
    _fan_out(event, idx, candidates)
    return event


def unflagged_orphan_film_ids():
    """Films that belong to NOTHING and aren't flagged ``orphaned_via_campaign`` —
    an integrity alert, not a normal state. We never delete films (ratings must
    survive), so a campaign-driven orphan is flagged and excluded, while an orphan
    from any *other* path (e.g. a collection delete) stays unflagged so it surfaces
    here for an admin to resolve (re-add to a collection).

    "Belongs to nothing" means **in no collection, in no member's Track AND in
    no member's log**. A Track may hold any film at all, and since Single Film
    logging and the Letterboxd import a member may LOG any film at all, so a film
    held only for one of those is legitimately present and must not raise the
    alert (it was firing on every deploy, for thousands of films).

    Read-only; returns a list of ``(id, title)``. See docs/campaigns-plan.md §8."""
    return list(
        Film.objects.filter(
            orphaned_via_campaign=False,
            track_memberships__isnull=True,
            seen_by__isnull=True,
            memberships__isnull=True,
        )
        .order_by("title")
        .values_list("id", "title")
    )


@transaction.atomic
def sync_collection_created(collection, actor=None):
    """Record the score impact of a collection whose memberships were just
    created in bulk (e.g. the AI build pipeline creates the collection + all its
    films in one shot). Bumps canon and fans out a single ``membership_added``
    event to everyone who'd seen any of its films, and re-mints the badge.

    The re-mint matters here specifically: ``Collection.save()`` mints the art
    on create, when the collection still has NO films, and this bulk path adds
    them afterwards without going through ``add_membership`` (which re-mints
    per film). Every AI-built collection therefore carried a badge reading
    "FILMS 0" with an empty list until someone ran ``mint_badges``.
    """
    _lock_canon("UPDATE")
    film_ids = list(
        CollectionFilm.objects.filter(collection=collection).values_list(
            "film_id", flat=True
        )
    )
    bump_canon_version()
    idx = catalog_index()
    candidates = UserFilm.objects.filter(film_id__in=film_ids).values_list(
        "user_id", flat=True
    )
    event = ScoreEvent.objects.create(
        kind=ScoreEvent.Kind.MEMBERSHIP_ADDED,
        actor=actor,
        collection=collection,
        weights_version_id=idx["weights"].version_id,
        detail={"collection": collection.name, "created": True, "films": len(film_ids)},
    )
    _fan_out(event, idx, candidates)
    _remint_badge(collection)
    return event


@transaction.atomic
def apply_weights(weights_dict, actor=None):
    """Insert a NEW immutable weights version and recalibrate every user. Global
    fan-out — the only all-users event. One ``weights_changed`` event."""
    _lock_canon("UPDATE")
    version = ScoringWeightsVersion.objects.create(
        activated_by=actor,
        note=weights_dict.get("note", ""),
        **{k: v for k, v in weights_dict.items() if k != "note"},
    )
    bump_canon_version()
    idx = catalog_index()
    candidates = UserFilm.objects.values_list("user_id", flat=True).distinct()
    event = ScoreEvent.objects.create(
        kind=ScoreEvent.Kind.WEIGHTS_CHANGED,
        actor=actor,
        weights_version=version,
        detail={"note": version.note},
    )
    _fan_out(event, idx, candidates)
    return event
