"""Presentation helper for a user's score timeline (the profile bottom section).

Reads the append-only ledger (``ScoreEventItem`` ⋈ ``ScoreEvent``) for one user,
newest first, paginated, and formats each row for display. Names come from the
event's snapshotted ``detail`` (so they survive a later film/collection delete),
falling back to the live FK.
"""

from decimal import Decimal

from django.urls import reverse

from .models import ScoreEvent
from .scoring import fmt_points

PER_PAGE = 10

# Cap how many titles the "and N more" hover tooltip lists. The tooltip is a quick
# peek, not an exhaustive index — a huge batch (e.g. a 152-film guest import) would
# otherwise build a tooltip taller than the viewport that clips + can't scroll. The
# "and N more" label still shows the true count.
_TIP_MAX_TITLES = 30

# kinds the *site* did to the user (vs. things the user did) — for styling.
_EDITORIAL = {
    ScoreEvent.Kind.MEMBERSHIP_ADDED,
    ScoreEvent.Kind.MEMBERSHIP_REMOVED,
    ScoreEvent.Kind.COLLECTION_DELETED,
    ScoreEvent.Kind.WEIGHTS_CHANGED,
    ScoreEvent.Kind.RECONCILE,
}


def _label(ev):
    d = ev.detail or {}
    film = d.get("film") or (ev.film.title if ev.film_id and ev.film else "")
    coll = d.get("collection") or (
        ev.collection.name if ev.collection_id and ev.collection else ""
    )
    K = ScoreEvent.Kind
    return {
        K.FILM_LOGGED: film or "A film",  # icon carries "logged"; don't repeat it
        K.FILM_UNLOGGED: f"Unlogged {film}" if film else "Unlogged a film",
        K.COLLECTION_COMPLETED: f"Completed {coll}"
        if coll
        else "Completed a collection",
        K.COLLECTION_UNCOMPLETED: f"Un-completed {coll}"
        if coll
        else "Un-completed a collection",
        K.MEMBERSHIP_ADDED: (
            f"“{coll}” added to the canon"
            if d.get("created")
            else (
                f"{film} added to “{coll}”"
                if film and coll
                else "A film was added to a collection"
            )
        ),
        K.MEMBERSHIP_REMOVED: (
            f"{film} removed from “{coll}”"
            if film and coll
            else "A film was removed from a collection"
        ),
        K.COLLECTION_DELETED: f"“{coll}” was removed"
        if coll
        else "A collection was removed",
        K.WEIGHTS_CHANGED: "Scoring was recalibrated",
        K.RECONCILE: "Score adjustment",
    }.get(ev.kind, ev.get_kind_display())


def _editorial_info(kind, delta):
    """A short explanation of an editorial (site-driven) row and how it moved the
    user's score — for the per-row info icon. "" for user events. Deliberately
    names no collection: a row can bundle several same-day changes of one kind."""
    if kind not in _EDITORIAL:
        return ""
    K = ScoreEvent.Kind
    # No collection names here: a single row can bundle several same-day editorial
    # changes (see the "and N more" list), so naming just one would be misleading.
    base = {
        K.MEMBERSHIP_ADDED: (
            "An editor added to the canon. A film is only ever counted once toward "
            "your score — one you'd already seen becomes worth a little more when it "
            "joins another collection (each extra membership adds less than the last), "
            "and completing a collection adds a separate bonus on top."
        ),
        K.MEMBERSHIP_REMOVED: (
            "An editor removed films from the canon's collections, which changes "
            "those collections' sizes and slightly re-weights the films still in them."
        ),
        K.COLLECTION_DELETED: (
            "An editor removed one or more collections from the canon, so the points "
            "their memberships and completion had contributed came back off your score."
        ),
        K.WEIGHTS_CHANGED: (
            "The scoring formula was recalibrated by an editor, so every score "
            "was recomputed."
        ),
        K.RECONCILE: (
            "A routine reconciliation corrected your score to match the current canon."
        ),
    }.get(kind, "An editorial change to the canon updated your score.")
    sign = "+" if float(delta) >= 0 else ""  # fmt_points supplies a minus for negatives
    return f"{base} Net effect on your score: {sign}{fmt_points(delta)} points."


# Verb prefix per event kind — the row reads "Verb: title · title …".
_VERB = {
    ScoreEvent.Kind.FILM_LOGGED: "Logged",
    ScoreEvent.Kind.FILM_UNLOGGED: "Unlogged",
    ScoreEvent.Kind.COLLECTION_COMPLETED: "Completed",
    ScoreEvent.Kind.COLLECTION_UNCOMPLETED: "Uncompleted",
    ScoreEvent.Kind.MEMBERSHIP_ADDED: "Added",
    ScoreEvent.Kind.MEMBERSHIP_REMOVED: "Removed",
    ScoreEvent.Kind.COLLECTION_DELETED: "Removed",
    ScoreEvent.Kind.WEIGHTS_CHANGED: "Recalibrated",
    ScoreEvent.Kind.RECONCILE: "Adjusted",
}


def _icon(kind):
    """Icon group (type) for the row's chip."""
    K = ScoreEvent.Kind
    if kind in (K.FILM_LOGGED, K.FILM_UNLOGGED):
        return "film"
    if kind in (K.COLLECTION_COMPLETED, K.COLLECTION_UNCOMPLETED):
        return "collection"
    return "editorial"


def _node(kind):
    """Spine node style: milestone (completion), loss (user reversal), editorial
    (site change), or a plain log."""
    K = ScoreEvent.Kind
    if kind in _EDITORIAL:
        return "editorial"
    if kind == K.COLLECTION_COMPLETED:
        return "milestone"
    if kind == K.COLLECTION_UNCOMPLETED:
        return "loss"
    return "log"  # film_logged AND film_unlogged use the neutral node


def _subject_link(ev):
    """``(title, url, film_id, slug)`` for the event's subject. A **film**
    subject carries its ``film_id`` (the view enriches it into a film-modal
    trigger, so a click opens the modal — never TMDB); a **collection**
    subject carries both its ``slug``, which the member page turns into an
    in-page drill-in via ``data-cdx``, and a ``url`` as the fallback for
    anywhere that doesn't intercept. Title is snapshotted (survives deletion).
    """
    d = ev.detail or {}
    k, K = ev.kind, ScoreEvent.Kind
    film_subject = k in (K.FILM_LOGGED, K.FILM_UNLOGGED, K.MEMBERSHIP_REMOVED) or (
        k == K.MEMBERSHIP_ADDED and not d.get("created")
    )
    coll_subject = k in (
        K.COLLECTION_COMPLETED,
        K.COLLECTION_UNCOMPLETED,
        K.COLLECTION_DELETED,
    ) or (k == K.MEMBERSHIP_ADDED and d.get("created"))
    if film_subject:
        title = d.get("film") or (ev.film.title if ev.film_id and ev.film else "")
        return title, "", (ev.film_id if ev.film_id and ev.film else None), ""
    if coll_subject:
        title = d.get("collection") or (
            ev.collection.name if ev.collection_id and ev.collection else ""
        )
        # A collection's address is /canon/#/c/<slug>. This used to build
        # "#<slug>", the pre-drill-in anchor form, so the link both left the
        # page AND landed on a /canon that no longer reads that hash.
        slug = ev.collection.slug if (ev.collection_id and ev.collection) else ""
        url = f"{reverse('canon')}#/c/{slug}" if slug else ""
        return title, url, None, slug
    return "", "", None, ""  # weights_changed, reconcile


def _row_display(kind, items):
    """(verb, shown_items, more_count, more_titles). ``shown_items`` is the first
    3 subjects as ``{title, url, film_id}`` — a ``film_id`` marks a film (rendered
    as a modal trigger), a ``url`` marks a collection link. The rest go into the
    "and N more" tooltip (plain text). Verb-only for weights/reconcile."""
    verb = _VERB.get(kind, "")
    # De-dupe subjects by their visible title: a same-day day+kind group can name
    # the same collection several times — one item per affected film, or (as when a
    # collection is deleted and re-created the same day) once for the now-deleted
    # collection [no link] and once for the live one [linked]. Both read identically
    # to the user, so collapse by title, preferring the linked copy. (Display only —
    # the score delta still sums over every item separately.)
    subjects, _by_title = [], {}
    for it in items:
        t, u, fid, slug = _subject_link(it.event)
        if not t:
            continue
        if t in _by_title:
            i = _by_title[t]
            _, ku, kfid, _ks = subjects[i]
            if not ku and not kfid and (u or fid):  # upgrade to the linked copy
                subjects[i] = (t, u, fid, slug)
            continue
        _by_title[t] = len(subjects)
        subjects.append((t, u, fid, slug))
    shown = [
        {"title": t, "url": u, "film_id": fid, "slug": slug}
        for t, u, fid, slug in subjects[:3]
    ]
    rest = [t for t, _, _, _ in subjects[3:]]
    # Cap the tooltip text so a very large batch can't build an off-screen tooltip
    # (the "and N more" label below still reflects the full count).
    if len(rest) > _TIP_MAX_TITLES:
        hidden = len(rest) - _TIP_MAX_TITLES
        more_titles = " · ".join(rest[:_TIP_MAX_TITLES]) + f" · …and {hidden} more"
    else:
        more_titles = " · ".join(rest)
    return verb, shown, len(rest), more_titles


def user_timeline(user, page=1, per_page=PER_PAGE):
    """Return ``(rows, has_more)`` — the timeline, **grouped by day + type**
    (all same-day events of one type collapse into a single row), newest first.
    Each row: ``{icon, node, label, delta, total, when, positive, count}``.

    Grouping is done in Python over the full ledger (a few columns), so a heavy
    day collapses to one row instead of dozens.
    """
    page = max(1, int(page or 1))
    # This is the SCORING timeline, so only score-moving items belong in it. A
    # film in no collection is worth nothing, so logging it writes a zero-delta
    # ledger item — a real record of the action, but not a scoring event. The
    # filter is per ITEM rather than per row: a day that mixes a canon log with
    # a non-canon one must list only the canon title, with the correct delta.
    # (The full log, canon or not, is what the Activity tab shows.)
    items = [
        it
        for it in user.score_timeline.select_related(
            "event", "event__film", "event__collection"
        ).order_by("-created_at", "-id")
        if it.points_delta != 0
    ]
    # bucket by (day, KIND) so each row is one action (one verb); newest-first
    # iteration keeps day-groups contiguous and orders them by their latest event.
    order, buckets = [], {}
    for it in items:
        key = (it.created_at.date(), it.event.kind)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(it)

    rows = []
    for date_, kind in order:
        its = buckets[(date_, kind)]
        delta = sum((it.points_delta for it in its), Decimal("0"))
        newest, oldest = its[0], its[-1]  # its[0] = most recent event of the group
        new_score = float(newest.total_after)
        beg_score = float(oldest.total_after) - float(oldest.points_delta)
        verb, item_links, more_count, more_titles = _row_display(kind, its)
        rows.append(
            {
                "icon": _icon(kind),
                "node": _node(kind),
                "verb": verb,
                "items": item_links,
                "more_count": more_count,
                "more_titles": more_titles,
                "beg": fmt_points(beg_score),
                "new": fmt_points(new_score),
                "when": date_,
                "positive": delta >= 0,
                "count": len(its),
                # Explanatory tooltip text — only editorial rows get one.
                "info": _editorial_info(kind, delta),
            }
        )

    start = (page - 1) * per_page
    return rows[start : start + per_page], len(rows) > start + per_page
