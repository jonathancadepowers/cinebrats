"""Editorial timeline rows carry an explanatory `info` string (for the per-row
info icon); user rows do not."""

from decimal import Decimal

import pytest

from scoring.models import ScoreEvent, ScoreEventItem
from scoring.timeline import user_timeline


@pytest.mark.django_db
def test_editorial_row_has_info_user_row_does_not(member):
    # Editorial: a collection was added to the canon (site-driven).
    ev1 = ScoreEvent.objects.create(
        kind=ScoreEvent.Kind.MEMBERSHIP_ADDED,
        detail={"collection": "French New Wave", "created": True},
    )
    ScoreEventItem.objects.create(
        event=ev1,
        user=member,
        points_delta=Decimal("3.00"),
        total_after=Decimal("3.00"),
    )
    # User: the user logged a film (not editorial).
    ev2 = ScoreEvent.objects.create(
        kind=ScoreEvent.Kind.FILM_LOGGED, detail={"film": "Breathless"}
    )
    ScoreEventItem.objects.create(
        event=ev2,
        user=member,
        points_delta=Decimal("2.00"),
        total_after=Decimal("5.00"),
    )

    rows, _ = user_timeline(member)
    by_node = {}
    for r in rows:
        by_node.setdefault(r["node"], []).append(r)

    editorial = by_node["editorial"][0]
    # The info NEVER names a collection — a row can bundle several same-day changes.
    assert "French New Wave" not in editorial["info"]
    assert "counted once" in editorial["info"]  # the key mechanic is spelled out
    assert "+3.00" in editorial["info"]  # spells out the score impact (signed)
    assert by_node["log"][0]["info"] == ""  # user events carry no info text


@pytest.mark.django_db
def test_added_row_lists_each_collection_once(member):
    # Regression: (re)creating a collection with films fires one MEMBERSHIP_ADDED
    # event PER film, all naming the same collection; a user who'd seen several of
    # them gets an item on each event, so the same-day row bucketed them and listed
    # the collection once per event. The row must list each collection ONCE.
    total = Decimal("0.00")
    # three separate add events for the same collection + one for another
    for coll in (
        "American Independent Cinema",
        "American Independent Cinema",
        "American Independent Cinema",
        "Spaghetti Western",
    ):
        ev = ScoreEvent.objects.create(
            kind=ScoreEvent.Kind.MEMBERSHIP_ADDED,
            detail={"collection": coll, "created": True},
        )
        total += Decimal("1.00")
        ScoreEventItem.objects.create(
            event=ev, user=member, points_delta=Decimal("1.00"), total_after=total
        )

    row = next(r for r in user_timeline(member)[0] if r["node"] == "editorial")
    titles = [i["title"] for i in row["items"]]
    assert len(titles) == 2  # deduped from 4 items to 2 distinct collections
    assert set(titles) == {"American Independent Cinema", "Spaghetti Western"}
    assert row["more_count"] == 0
    assert row["count"] == 4  # all 4 items still counted (score math unaffected)


@pytest.mark.django_db
def test_added_row_dedupes_deleted_and_recreated_same_collection(member):
    # Regression (prod): a collection deleted then re-created the same day leaves two
    # same-day MEMBERSHIP_ADDED events with the SAME title — one for the now-deleted
    # collection (no live FK -> no link) and one for the live re-created one (linked).
    # They must collapse to ONE row entry, keeping the working link.
    from tests.factories import CollectionFactory

    live = CollectionFactory(name="American Independent Cinema")
    # the re-created, live collection (linked)
    ev_live = ScoreEvent.objects.create(
        kind=ScoreEvent.Kind.MEMBERSHIP_ADDED,
        collection=live,
        detail={"collection": live.name, "created": True},
    )
    ScoreEventItem.objects.create(
        event=ev_live,
        user=member,
        points_delta=Decimal("1.00"),
        total_after=Decimal("1.00"),
    )
    # the first-run collection, since deleted (title only, no live FK -> no link)
    ev_dead = ScoreEvent.objects.create(
        kind=ScoreEvent.Kind.MEMBERSHIP_ADDED,
        detail={"collection": "American Independent Cinema", "created": True},
    )
    ScoreEventItem.objects.create(
        event=ev_dead,
        user=member,
        points_delta=Decimal("1.00"),
        total_after=Decimal("2.00"),
    )

    row = next(r for r in user_timeline(member)[0] if r["node"] == "editorial")
    aic = [i for i in row["items"] if i["title"] == "American Independent Cinema"]
    assert len(aic) == 1  # collapsed despite one linked + one unlinked copy
    assert aic[0]["url"]  # and the surviving entry keeps the working link
