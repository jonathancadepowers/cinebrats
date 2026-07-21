"""Presentation helper for a user's score timeline (the profile bottom section).

Reads the append-only ledger (``ScoreEventItem`` ⋈ ``ScoreEvent``) for one user,
newest first, paginated, and formats each row for display. Names come from the
event's snapshotted ``detail`` (so they survive a later film/collection delete),
falling back to the live FK.
"""
from .models import ScoreEvent

PER_PAGE = 20

# kinds the *site* did to the user (vs. things the user did) — for styling.
_EDITORIAL = {
    ScoreEvent.Kind.MEMBERSHIP_ADDED, ScoreEvent.Kind.MEMBERSHIP_REMOVED,
    ScoreEvent.Kind.COLLECTION_DELETED, ScoreEvent.Kind.WEIGHTS_CHANGED,
    ScoreEvent.Kind.RECONCILE,
}


def _label(ev):
    d = ev.detail or {}
    film = d.get("film") or (ev.film.title if ev.film_id and ev.film else "")
    coll = d.get("collection") or (ev.collection.name if ev.collection_id and ev.collection else "")
    K = ScoreEvent.Kind
    return {
        K.FILM_LOGGED: f"Logged {film}" if film else "Logged a film",
        K.FILM_UNLOGGED: f"Unlogged {film}" if film else "Unlogged a film",
        K.COLLECTION_COMPLETED: f"Completed {coll}" if coll else "Completed a collection",
        K.COLLECTION_UNCOMPLETED: f"Un-completed {coll}" if coll else "Un-completed a collection",
        K.MEMBERSHIP_ADDED: (
            f"“{coll}” added to the canon" if d.get("created")
            else (f"{film} added to “{coll}”" if film and coll else "A film was added to a collection")
        ),
        K.MEMBERSHIP_REMOVED: (
            f"{film} removed from “{coll}”" if film and coll else "A film was removed from a collection"
        ),
        K.COLLECTION_DELETED: f"“{coll}” was removed" if coll else "A collection was removed",
        K.WEIGHTS_CHANGED: "Scoring was recalibrated",
        K.RECONCILE: "Score adjustment",
    }.get(ev.kind, ev.get_kind_display())


def user_timeline(user, page=1, per_page=PER_PAGE):
    """Return ``(rows, has_more)`` for the user's timeline page (newest first).
    Each row: ``{kind, label, delta, total, when, is_editorial, positive}``."""
    page = max(1, int(page or 1))
    start = (page - 1) * per_page
    qs = (
        user.score_timeline
        .select_related("event", "event__film", "event__collection")
        .order_by("-created_at", "-id")
    )
    items = list(qs[start:start + per_page + 1])   # +1 to detect "has more"
    has_more = len(items) > per_page
    rows = []
    for it in items[:per_page]:
        ev = it.event
        delta = it.points_delta
        rows.append({
            "kind": ev.kind,
            "label": _label(ev),
            "delta": f"{delta:+.2f}",
            "total": f"{it.total_after:.2f}",
            "when": it.created_at,
            "is_editorial": ev.kind in _EDITORIAL,
            "positive": delta >= 0,
        })
    return rows, has_more
