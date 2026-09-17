"""The tracking section is organized into **groups by type** — one collapsible
sub-box per group, each showing that type's activity (its ``TrackerEvent``s).

Each owning app registers its group(s) at app-ready with ``register_group`` —
a label, an icon key, and the set of ``TrackerEvent.Source`` values that belong
to it. Adding a new tracked type = register one group (and emit its events). The
/settings view iterates registered groups and lists each one's events, so no UI
change is needed.

``tracking`` never imports the owning apps; they depend on it (loose-coupling via
the ``source`` string, same as the loose subject ref on ``TrackerEvent``).
"""

from django.utils.text import slugify

_GROUPS = []  # ordered: {"key", "label", "icon", "sources": [source, …]}

# Events per page inside a sub-box; the "Load more" button fetches the next page.
PER_PAGE = 10


def register_group(
    label,
    *,
    icon,
    sources,
    empty="",
    empty_url="",
    empty_label="",
    feature="",
):
    """Register an activity group. ``key`` (a slug of the label) is its stable id
    for the pagination endpoint. Idempotent on label (re-registering replaces).

    ``feature`` names the product feature the group belongs to, so a front-end
    switch can hide its box while the events keep being recorded ("community" =
    campaigns + the editorial poll; see settings.SHOW_COMMUNITY_FEATURES).

    ``empty`` / ``empty_url`` / ``empty_label`` are the group's empty state: what
    this box will hold once there is anything in it, and where the member goes to
    put something there. Each group says its own thing — a generic line repeated
    down the card tells a member nothing."""
    entry = {
        "key": slugify(label),
        "label": label,
        "icon": icon,
        "sources": [str(s) for s in sources],
        "empty": empty,
        "empty_url": empty_url,
        "empty_label": empty_label,
        "feature": feature,
    }
    for i, g in enumerate(_GROUPS):
        if g["label"] == label:
            _GROUPS[i] = entry
            return entry
    _GROUPS.append(entry)
    return entry


def groups():
    """The registered group definitions, in registration order."""
    return list(_GROUPS)


def _group_qs(user, group):
    from .models import TrackerEvent

    return TrackerEvent.objects.filter(user=user, source__in=group["sources"]).order_by(
        "-created_at"
    )


def groups_for(user):
    """Each group with its first page of ``events`` for ``user`` (newest first), a
    total ``count``, and ``num_pages`` / ``page_range`` for the in-box numbered
    pager. Empty groups are still returned (the sub-box shows an empty note), so
    the set of sub-boxes is stable."""
    out = []
    for g in _GROUPS:
        qs = _group_qs(user, g)
        count = qs.count()
        num_pages = max(1, -(-count // PER_PAGE))  # ceil
        out.append(
            {
                **g,
                "events": list(qs[:PER_PAGE]),
                "count": count,
                "num_pages": num_pages,
                "page_range": range(1, num_pages + 1),
            }
        )
    return out


def group_page(user, key, page):
    """(events, has_more) for one group's page (1-based, ``PER_PAGE`` each). Used
    by the pager endpoint. Unknown ``key`` → ([], False)."""
    group = next((g for g in _GROUPS if g["key"] == key), None)
    if not group:
        return [], False
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    start = (page - 1) * PER_PAGE
    rows = list(_group_qs(user, group)[start : start + PER_PAGE + 1])
    return rows[:PER_PAGE], len(rows) > PER_PAGE
