"""The Logger's third mode: correcting films you have already logged.

The other two modes answer "what have I not logged yet". This one answers
"what did I get wrong" — and it is the only screen on the site that can fix a
rating, a watch date or a mistaken log without opening anything.

Its list endpoint is the part worth testing hard: the writes behind the three
controls are the ordinary ``log_film`` / ``set_watch_date`` / ``unlog_film``
endpoints, already covered elsewhere, and reusing them is deliberate — a
correction must score exactly as the original action did.
"""

from datetime import date

import pytest

from catalog.views import _EDIT_PAGE
from tests.factories import (
    CollectionFilmFactory,
    FilmFactory,
    UserFactory,
    UserFilmFactory,
)

pytestmark = pytest.mark.django_db

URL = "/logger/logged/"


# Film.release_date is NOT NULL, so a release year is always given; the tests
# that care about it pass their own.
def _logged(user, title, *, watched, released=1990, canon=False, rating="0.50"):
    film = FilmFactory(title=title, release_date=date(released, 1, 1))
    if canon:
        CollectionFilmFactory(film=film)
    return UserFilmFactory(user=user, film=film, watch_date=watched, rating=rating)


class TestWhoCanSeeIt:
    def test_a_logged_out_visitor_is_sent_away(self, client):
        assert client.get(URL).status_code in (302, 403)

    def test_it_only_ever_answers_with_your_own_log(self, client):
        mine, theirs = UserFactory(), UserFactory()
        _logged(mine, "Mine", watched=date(2026, 1, 1))
        _logged(theirs, "Theirs", watched=date(2026, 1, 1))
        client.force_login(mine)

        titles = [f["title"] for f in client.get(URL).json()["films"]]

        assert titles == ["Mine"]


class TestWhatARowCarries:
    def test_a_row_carries_what_the_editor_edits(self, client):
        user = UserFactory()
        _logged(
            user,
            "Blue Velvet",
            watched=date(2026, 5, 4),
            released=1986,
            canon=True,
            rating="0.82",
        )
        client.force_login(user)

        row = client.get(URL).json()["films"][0]

        assert row["title"] == "Blue Velvet"
        assert row["year"] == 1986
        assert row["rating"] == "0.82"
        assert row["watch_date"] == "2026-05-04"
        assert row["canon"] is True

    def test_a_film_in_no_collection_says_so_rather_than_being_hidden(self, client):
        """A member can log anything; the row says which side of the canon it
        falls on instead of leaving it out of their own log."""
        user = UserFactory()
        _logged(user, "Zombeavers", watched=date(2026, 5, 4), released=2014)
        client.force_login(user)

        assert client.get(URL).json()["films"][0]["canon"] is False

    def test_no_watch_date_comes_back_as_an_empty_string_not_a_missing_key(
        self, client
    ):
        """ "Seen, but I don't remember when" is a real value the editor shows
        and can write back — not an absent field."""
        user = UserFactory()
        _logged(user, "Braveheart", watched=None, released=1995)
        client.force_login(user)

        assert client.get(URL).json()["films"][0]["watch_date"] == ""


class TestTheOrder:
    def test_newest_watched_first_with_the_undated_last(self, client):
        """Postgres sorts NULLs first under a plain descending date, which
        would open the editor on the films that have no date at all — on an
        imported log, almost all of them."""
        user = UserFactory()
        _logged(user, "Undated", watched=None)
        _logged(user, "Older", watched=date(2026, 1, 1))
        _logged(user, "Newest", watched=date(2026, 9, 1))
        client.force_login(user)

        titles = [f["title"] for f in client.get(URL).json()["films"]]

        assert titles == ["Newest", "Older", "Undated"]


class TestTheFilters:
    def test_a_watch_year_narrows_to_that_year(self, client):
        user = UserFactory()
        _logged(user, "In 2025", watched=date(2025, 6, 1))
        _logged(user, "In 2026", watched=date(2026, 6, 1))
        client.force_login(user)

        body = client.get(URL, {"watched": "2025"}).json()

        assert [f["title"] for f in body["films"]] == ["In 2025"]
        assert body["total"] == 1

    def test_the_undated_pile_is_reachable_as_a_filter(self, client):
        """The point of the mode for an imported log: thousands of films with
        no diary date, which is exactly the set you sit down to fix."""
        user = UserFactory()
        _logged(user, "Dated", watched=date(2026, 6, 1))
        _logged(user, "No idea", watched=None)
        client.force_login(user)

        body = client.get(URL, {"watched": "unknown"}).json()

        assert [f["title"] for f in body["films"]] == ["No idea"]

    def test_a_release_year_narrows_to_that_year(self, client):
        user = UserFactory()
        _logged(user, "Old", watched=date(2026, 1, 1), released=1975)
        _logged(user, "New", watched=date(2026, 1, 2), released=2014)
        client.force_login(user)

        assert [
            f["title"] for f in client.get(URL, {"released": "1975"}).json()["films"]
        ] == ["Old"]

    def test_the_two_filters_narrow_together(self, client):
        user = UserFactory()
        _logged(user, "Both", watched=date(2026, 1, 1), released=1975)
        _logged(user, "Wrong year watched", watched=date(2025, 1, 1), released=1975)
        _logged(user, "Wrong year released", watched=date(2026, 1, 1), released=1999)
        client.force_login(user)

        body = client.get(URL, {"watched": "2026", "released": "1975"}).json()

        assert [f["title"] for f in body["films"]] == ["Both"]

    def test_a_rating_band_narrows_to_its_own_bounds(self, client):
        user = UserFactory()
        _logged(user, "Loved", watched=date(2026, 1, 1), rating="0.90")
        _logged(user, "Liked", watched=date(2026, 1, 2), rating="0.60")
        _logged(user, "Shrugged", watched=date(2026, 1, 3), rating="0.10")
        client.force_login(user)

        body = client.get(URL, {"rmin": "0.50", "rmax": "0.74"}).json()

        assert [f["title"] for f in body["films"]] == ["Liked"]
        assert body["total"] == 1

    def test_the_bands_partition_the_log_with_no_film_in_two_of_them(self, client):
        """The written bands share their edges (0.75 is in both the top two),
        so a film on one would be counted twice and the band counts would not
        add up to the log. The bounds the endpoint takes do not overlap."""
        user = UserFactory()
        # One film on every band edge, where a double-count would show.
        for i, r in enumerate(
            ["1.00", "0.75", "0.74", "0.50", "0.49", "0.25", "0.24", "0.00"]
        ):
            _logged(user, f"Rated {r} #{i}", watched=date(2026, 1, 1), rating=r)
        client.force_login(user)

        bands = client.get(URL).json()["rating_bands"]
        counted = sum(
            client.get(URL, {"rmin": b["min"], "rmax": b["max"]}).json()["total"]
            for b in bands
        )

        assert counted == 8

    def test_a_perfect_rating_is_in_the_top_band(self, client):
        """The bands used to end at a 1.001 sentinel, which Django quantizes
        to the field's two decimals — ``rating__lt=1.001`` became
        ``rating < 1.00`` and dropped every perfect rating on the floor."""
        user = UserFactory()
        _logged(user, "Perfect", watched=date(2026, 1, 1), rating="1.00")
        client.force_login(user)

        top = client.get(URL).json()["rating_bands"][0]
        body = client.get(URL, {"rmin": top["min"], "rmax": top["max"]}).json()

        assert [f["title"] for f in body["films"]] == ["Perfect"]

    def test_the_unrated_pile_is_reachable_as_a_filter(self, client):
        """Same reason the undated pile is: a Letterboxd import can carry
        thousands of films watched but never rated, and they are exactly the
        set a member sits down to work through."""
        user = UserFactory()
        _logged(user, "Rated", watched=date(2026, 1, 1), rating="0.50")
        _logged(user, "No verdict", watched=date(2026, 1, 2), rating=None)
        client.force_login(user)

        body = client.get(URL, {"rated": "none"}).json()

        assert [f["title"] for f in body["films"]] == ["No verdict"]
        assert client.get(URL).json()["unrated"] == 1

    def test_all_three_filters_narrow_together(self, client):
        user = UserFactory()
        _logged(
            user, "All three", watched=date(2026, 1, 1), released=1975, rating="0.90"
        )
        _logged(
            user,
            "Wrong watched",
            watched=date(2025, 1, 1),
            released=1975,
            rating="0.90",
        )
        _logged(
            user,
            "Wrong released",
            watched=date(2026, 1, 1),
            released=1999,
            rating="0.90",
        )
        _logged(
            user, "Wrong rating", watched=date(2026, 1, 1), released=1975, rating="0.10"
        )
        client.force_login(user)

        body = client.get(
            URL,
            {"watched": "2026", "released": "1975", "rmin": "0.75", "rmax": "1.00"},
        ).json()

        assert [f["title"] for f in body["films"]] == ["All three"]

    def test_a_rating_bound_that_is_not_a_number_is_ignored_rather_than_an_error(
        self, client
    ):
        user = UserFactory()
        _logged(user, "Anything", watched=date(2026, 1, 1), rating="0.50")
        client.force_login(user)

        body = client.get(URL, {"rmin": "deeply", "rmax": "9"}).json()

        assert body["total"] == 1

    def test_a_filter_that_is_not_a_year_is_ignored_rather_than_an_error(self, client):
        user = UserFactory()
        _logged(user, "Anything", watched=date(2026, 1, 1))
        client.force_login(user)

        body = client.get(URL, {"watched": "tuesday", "released": "lots"}).json()

        assert body["total"] == 1


class TestTheYearsOffered:
    def test_the_control_only_offers_years_the_member_actually_has(self, client):
        user = UserFactory()
        _logged(user, "A", watched=date(2024, 1, 1), released=1975)
        _logged(user, "B", watched=date(2026, 1, 1), released=1999)
        _logged(user, "C", watched=None, released=1999)
        client.force_login(user)

        body = client.get(URL).json()

        assert body["watch_years"] == [2026, 2024]
        assert body["release_years"] == [1999, 1975]
        assert body["undated"] == 1

    def test_the_years_describe_the_whole_log_not_the_filtered_slice(self, client):
        """Narrowing to one year must not erase every other year from the
        control that did the narrowing — there would be no way back."""
        user = UserFactory()
        _logged(user, "A", watched=date(2024, 1, 1))
        _logged(user, "B", watched=date(2026, 1, 1))
        client.force_login(user)

        body = client.get(URL, {"watched": "2024"}).json()

        assert body["total"] == 1
        assert body["watch_years"] == [2026, 2024]


class TestTheBandsOffered:
    """The RATED control's stops come from the server, because they are the
    same bands the profile groups a member's films by. The two surfaces must
    not be able to drift apart — that is what ``accounts.bands`` is for."""

    def test_the_bands_are_the_ones_the_profile_groups_by(self, client):
        from accounts.bands import RATING_BANDS

        client.force_login(UserFactory())

        bands = client.get(URL).json()["rating_bands"]

        assert [b["label"] for b in bands] == [b[2] for b in RATING_BANDS]
        assert [b["range"] for b in bands] == [b[3] for b in RATING_BANDS]

    def test_the_endpoint_and_the_profile_band_a_log_identically(self, client):
        """One in SQL, one in Python — the only reason that is safe is that
        both read the same pair of exact two-decimal bounds."""
        from accounts.views import _watched_band_ids

        user = UserFactory()
        for i, r in enumerate(["1.00", "0.80", "0.75", "0.60", "0.30", "0.24", "0.00"]):
            _logged(user, f"Film {i}", watched=date(2026, 1, 1), rating=r)
        client.force_login(user)

        bands = client.get(URL).json()["rating_bands"]
        by_endpoint = [
            client.get(URL, {"rmin": b["min"], "rmax": b["max"]}).json()["total"]
            for b in bands
        ]
        buckets, _unrated = _watched_band_ids(user)

        assert by_endpoint == [len(b) for b in buckets]


class TestTheSort:
    """One sort, not a stack. Each has to put its own missing values last —
    the editor opens on the films it can tell you something about."""

    def test_the_default_is_newest_watched_with_the_undated_last(self, client):
        user = UserFactory()
        _logged(user, "Older", watched=date(2025, 1, 1))
        _logged(user, "No idea", watched=None)
        _logged(user, "Newest", watched=date(2026, 6, 1))
        client.force_login(user)

        titles = [f["title"] for f in client.get(URL).json()["films"]]

        assert titles == ["Newest", "Older", "No idea"]

    def test_title_ignores_a_leading_article(self, client):
        """A library catalogue files "The Third Man" under T-h-i-r-d, and so
        does the canon — ``catalog.sorting`` is the one alphabet."""
        user = UserFactory()
        for t in ("Zodiac", "The Apartment", "An Education", "Barry Lyndon"):
            _logged(user, t, watched=date(2026, 1, 1))
        client.force_login(user)

        titles = [
            f["title"] for f in client.get(URL, {"sort": "title"}).json()["films"]
        ]

        assert titles == ["The Apartment", "Barry Lyndon", "An Education", "Zodiac"]

    def test_title_sort_pages_without_repeating_or_dropping_a_row(self, client):
        user = UserFactory()
        for n in range(_EDIT_PAGE + 5):
            _logged(user, f"Film {n:03d}", watched=date(2026, 1, 1))
        client.force_login(user)

        first = client.get(URL, {"sort": "title"}).json()
        second = client.get(URL, {"sort": "title", "page": 2}).json()
        titles = [f["title"] for f in first["films"] + second["films"]]

        assert len(titles) == _EDIT_PAGE + 5
        assert len(set(titles)) == len(titles)
        assert titles == sorted(titles)

    def test_rating_sorts_highest_first_with_the_unrated_last(self, client):
        user = UserFactory()
        _logged(user, "Middling", watched=date(2026, 1, 1), rating="0.50")
        _logged(user, "No verdict", watched=date(2026, 1, 2), rating=None)
        _logged(user, "Loved", watched=date(2026, 1, 3), rating="0.95")
        client.force_login(user)

        titles = [
            f["title"] for f in client.get(URL, {"sort": "rating"}).json()["films"]
        ]

        assert titles == ["Loved", "Middling", "No verdict"]

    def test_release_date_sorts_newest_first(self, client):
        user = UserFactory()
        _logged(user, "Old", watched=date(2026, 1, 1), released=1953)
        _logged(user, "New", watched=date(2026, 1, 2), released=2021)
        client.force_login(user)

        titles = [
            f["title"] for f in client.get(URL, {"sort": "released"}).json()["films"]
        ]

        assert titles == ["New", "Old"]

    def test_the_sort_narrows_alongside_the_filters(self, client):
        user = UserFactory()
        _logged(user, "Kept", watched=date(2026, 1, 1), rating="0.90")
        _logged(user, "Also kept", watched=date(2026, 1, 2), rating="0.80")
        _logged(user, "Filtered out", watched=date(2026, 1, 3), rating="0.10")
        client.force_login(user)

        body = client.get(URL, {"sort": "title", "rmin": "0.75", "rmax": "1.00"}).json()

        assert [f["title"] for f in body["films"]] == ["Also kept", "Kept"]
        assert body["total"] == 2

    def test_a_sort_that_does_not_exist_falls_back_rather_than_erroring(self, client):
        user = UserFactory()
        _logged(user, "Only one", watched=date(2026, 1, 1))
        client.force_login(user)

        assert client.get(URL, {"sort": "vibes"}).json()["total"] == 1

    def test_the_control_only_offers_sorts_the_endpoint_performs(self, client):
        from catalog.views import _EDIT_SORTS

        client.force_login(UserFactory())

        offered = [s["value"] for s in client.get(URL).json()["sorts"]]

        assert set(offered) == set(_EDIT_SORTS)


class TestTheLoadMoreButtonSaysWhatIsLeft:
    def test_it_counts_the_rows_the_filter_still_has(self, client):
        user = UserFactory()
        for n in range(_EDIT_PAGE + 5):
            _logged(user, f"Film {n:03d}", watched=date(2026, 1, 1))
        client.force_login(user)

        body = client.get(URL).json()

        # The client subtracts what it has rendered from this.
        assert body["total"] == _EDIT_PAGE + 5
        assert body["has_more"] is True

    def test_the_last_page_says_there_is_nothing_more(self, client):
        user = UserFactory()
        _logged(user, "Only one", watched=date(2026, 1, 1))
        client.force_login(user)

        assert client.get(URL).json()["has_more"] is False


class TestTheRowOpensTheFilm:
    def test_the_title_and_the_poster_carry_only_the_film_id(self, client):
        """A list that runs to thousands of rows cannot carry a modal payload
        per row — the shared ``[data-cf]`` handler hydrates on first click."""
        client.force_login(UserFactory())

        html = client.get("/logger/").content.decode()

        assert "data-cf=\"' + esc(f.film_id) + '\"" in html
        # ...and the row builder puts it on both the poster and the title.
        assert '\'<img class="l2-erow__p"' in html
        assert "'<div class=\"l2-erow__t\"' + open_ +" in html


class TestPaging:
    def test_a_full_page_says_there_is_more_and_the_next_page_continues_it(
        self, client
    ):
        user = UserFactory()
        for n in range(_EDIT_PAGE + 5):
            _logged(user, f"Film {n:03d}", watched=date(2026, 1, 1))
        client.force_login(user)

        first = client.get(URL).json()
        second = client.get(URL, {"page": 2}).json()

        assert len(first["films"]) == _EDIT_PAGE
        assert first["has_more"] is True
        assert first["total"] == _EDIT_PAGE + 5
        assert len(second["films"]) == 5
        assert second["has_more"] is False
        # No row may appear on both pages, or scrolling would repeat films.
        assert not {f["film_id"] for f in first["films"]} & {
            f["film_id"] for f in second["films"]
        }

    def test_only_the_first_page_carries_the_year_lists(self, client):
        """They describe the whole log, so later pages are the same question
        asked again — and the client builds the controls once."""
        user = UserFactory()
        for n in range(_EDIT_PAGE + 1):
            _logged(user, f"Film {n:03d}", watched=date(2026, 1, 1))
        client.force_login(user)

        assert "watch_years" in client.get(URL).json()
        assert "watch_years" not in client.get(URL, {"page": 2}).json()

    def test_a_nonsense_page_falls_back_to_the_first(self, client):
        user = UserFactory()
        _logged(user, "Only", watched=date(2026, 1, 1))
        client.force_login(user)

        assert client.get(URL, {"page": "banana"}).json()["films"][0]["title"] == "Only"
        assert client.get(URL, {"page": "-3"}).json()["films"][0]["title"] == "Only"


class TestTheModeIsReachable:
    def test_the_editor_is_reachable_from_the_mode_control(self, client):
        """Edit mode sits on the first level of the control — it is a
        different job from logging, not a third place to log from."""
        client.force_login(UserFactory())

        html = client.get("/logger/").content.decode()

        assert 'data-l2-mode-b="edit"' in html
        assert "data-l2-edit" in html

    def test_the_editor_offers_all_three_filters(self, client):
        client.force_login(UserFactory())

        html = client.get("/logger/").content.decode()

        for attr in (
            "data-l2-fwatched",
            "data-l2-freleased",
            "data-l2-frated",
            "data-l2-fsort",
        ):
            assert attr in html

    def test_the_edit_pane_ships_empty_and_fills_itself(self, client):
        """The list is the page's one unbounded query and most visits never
        open the tab, so nothing is rendered into it server-side."""
        client.force_login(UserFactory())

        html = client.get("/logger/").content.decode()

        assert "data-l2-edit" in html
        # The rows container ships empty — the markup for a row exists only
        # inside the script that builds them on demand.
        assert '<div class="l2-edit__rows" data-l2-erows></div>' in html


class TestTheWatchDatePicker:
    """The date is set through a picker of our own, not a native date input.

    Three reasons it had to be: the browser's calendar is a different widget
    on every machine and lands mid-page in a style nothing else here shares;
    it reads as three separate number fields; and it has no way at all to say
    "I don't remember when", which on an imported log is the answer for most
    films.
    """

    def test_the_page_ships_the_picker_and_no_native_date_input(self, client):
        client.force_login(UserFactory())

        html = client.get("/logger/").content.decode()

        assert "data-l2-dp" in html
        # The editor's rows no longer build one. (The shared film modal still
        # has its own native field — a separate component, not this screen.)
        assert "data-edate" not in html
        assert "data-ewhen" in html

    def test_the_picker_offers_both_answers_the_diary_accepts(self, client):
        """A day, or no day at all — the second is a real stored value
        (``watch_date`` NULL), not a failure to answer."""
        client.force_login(UserFactory())

        html = client.get("/logger/").content.decode()

        assert "data-l2-dp-grid" in html
        assert "data-l2-dp-unknown" in html

    def test_clearing_a_date_stores_a_real_null(self, client):
        """The endpoint the picker posts to. "unknown" is the wire value for
        "seen, but I don't remember when"."""
        user = UserFactory()
        uf = _logged(user, "Braveheart", watched=date(2026, 5, 1))
        client.force_login(user)

        body = client.post(
            f"/films/{uf.film_id}/watch-date/", {"watch_date": "unknown"}
        ).json()

        uf.refresh_from_db()
        assert body["ok"] is True
        assert body["watch_date"] == ""
        assert uf.watch_date is None

    def test_setting_a_date_echoes_back_what_was_stored(self, client):
        """The row and its toast are rendered from the server's answer, not
        from the value the client sent, so neither can claim a date the row
        did not take."""
        user = UserFactory()
        uf = _logged(user, "Blue Velvet", watched=None)
        client.force_login(user)

        body = client.post(
            f"/films/{uf.film_id}/watch-date/", {"watch_date": "2026-05-04"}
        ).json()

        uf.refresh_from_db()
        assert body["watch_date"] == "2026-05-04"
        assert uf.watch_date == date(2026, 5, 4)


class TestTheHiddenAttributeIsNotShadowed:
    """Regression. A class that sets `display` beats a bare `hidden`
    attribute, so every element the editor toggles that way needs its own
    `[hidden]` rule. The Load more button did not have one and sat there on a
    filtered list with nothing left to load — the JS had been setting
    `.hidden` correctly all along.
    """

    def test_every_toggled_element_restates_hidden_in_css(self, client):
        client.force_login(UserFactory())
        html = client.get("/logger/").content.decode()

        for rule in (
            ".l2-more[hidden]{display:none}",
            ".l2-edit[hidden]{display:none}",
            ".l2-bar[hidden]{display:none}",
            ".l2-dp[hidden]{display:none}",
        ):
            assert rule in html, f"missing {rule}"
