"""The Activity diary's period index and section toolbar.

The index folds older years under their decade (the current decade's years,
the current year among them, stay flat), and a big period gets a one-row A–Z
strip that works on the rows the section already holds. Both are rendered server-side here; the
behaviour is client-side, so these pin the markup it hangs off.
"""

from datetime import date

import pytest
from django.utils import timezone

from accounts.views import _log_index
from tests.factories import FilmFactory, UserFactory, UserFilmFactory


def _watched(owner, d, title=None):
    uf = UserFilmFactory(
        user=owner, film=FilmFactory(title=title) if title else FilmFactory()
    )
    uf.watch_date = d
    uf.save(update_fields=["watch_date"])
    return uf


class TestLogIndex:
    def test_current_decade_years_stay_flat_and_older_years_fold(self):
        this_year = timezone.now().year
        this_decade = (this_year // 10) * 10
        groups = [
            {"key": str(this_year), "label": str(this_year), "count": 2},
            {"key": str(this_decade + 1), "label": "y1", "count": 5},
            {"key": str(this_decade), "label": "y0", "count": 1},
            {"key": str(this_decade - 6), "label": "y-6", "count": 7},
            {"key": str(this_decade - 11), "label": "y-11", "count": 3},
        ]
        index = _log_index(groups)
        assert [e["kind"] for e in index] == [
            "year",
            "year",
            "year",
            "decade",
            "decade",
        ]
        last, older = index[3], index[4]
        assert (last["label"], last["count"]) == (f"{this_decade - 10}s", 7)
        assert [g["key"] for g in last["years"]] == [str(this_decade - 6)]
        assert (older["label"], older["count"]) == (f"{this_decade - 20}s", 3)
        # every decade starts folded
        assert [e["open"] for e in index[3:]] == [False, False]

    def test_no_past_years_means_no_decades(self):
        assert _log_index([{"key": "2026-01", "label": "Jan 2026", "count": 1}]) == [
            {
                "kind": "month",
                "group": {"key": "2026-01", "label": "Jan 2026", "count": 1},
            }
        ]


@pytest.mark.django_db
class TestTheRenderedIndex:
    def test_past_years_render_under_decade_headers(self, client):
        owner = UserFactory(profile_slug="decade-owner", profile_private=False)
        this_year = timezone.now().year
        for _ in range(10):  # fill the Recently Watched head
            _watched(owner, date(this_year, 1, 2))
        _watched(owner, date(2015, 6, 1), title="Mid Tens Film")
        _watched(owner, date(2003, 6, 1), title="Aughts Film")
        body = client.get(f"/{owner.profile_slug}/").content.decode()
        assert 'data-log2-dec="d2010"' in body
        assert 'data-log2-dec="d2000"' in body
        assert ">2010s<" in body and ">2000s<" in body
        # the years themselves are still the selectable periods
        assert 'data-log2="2015"' in body
        assert 'data-log2="2003"' in body
        # a year from the current decade is a top-level row, not grouped
        _watched(owner, date(this_year - 1, 6, 1))
        body2 = client.get(f"/{owner.profile_slug}/").content.decode()
        assert f'data-log2="{this_year - 1}"' in body2
        assert f'data-log2-dec="d{(this_year // 10) * 10}"' not in body2
        # no glyphs and no captions: the runs are parted by hairlines alone
        assert "log2__ico" not in body2 and "log2__lbl" not in body2
        assert body2.count('class="log2__sep"') >= 1
        # every decade is folded on load
        assert 'class="log2__dec" data-log2-dec="d2010"' in body
        assert 'class="log2__dec" data-log2-dec="d2000"' in body
        assert "log2__dec is-open" not in body

    def test_rows_carry_their_watch_date_and_the_toolbar_exists(self, client):
        owner = UserFactory(profile_slug="toolbar-owner", profile_private=False)
        this_year = timezone.now().year
        for _ in range(10):
            _watched(owner, date(this_year, 1, 2))
        _watched(owner, date(2015, 6, 1))
        body = client.get(f"/{owner.profile_slug}/").content.decode()
        assert "data-log2-tools" in body
        assert "data-lt-jump" in body
        # the header carries the two-way order switch, Newest pressed by default
        assert 'data-lt-sort="watch" aria-pressed="true"' in body
        assert 'data-lt-sort="title" aria-pressed="false"' in body
        # no search box anywhere in the toolbar
        tools = body[body.find("data-log2-tools") : body.find("data-lt-jump")]
        assert 'type="search"' not in tools and "Search" not in tools
        # Only the first period ships its rows on first paint, and those carry
        # the watch date the client sorts and jumps by.
        assert f'data-watched="{this_year}-01-02"' in body

    def test_the_group_endpoint_rows_carry_a_watch_date(self, client):
        owner = UserFactory(profile_slug="endpoint-owner", profile_private=False)
        this_year = timezone.now().year
        for _ in range(10):
            _watched(owner, date(this_year, 1, 2))
        _watched(owner, date(2015, 6, 1))
        rows = client.get(
            f"/{owner.profile_slug}/activity-log-group/?group=2015"
        ).json()["rows"]
        assert rows[0]["watch_date"] == "2015-06-01"
