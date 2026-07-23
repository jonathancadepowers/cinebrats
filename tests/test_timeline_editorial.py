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
