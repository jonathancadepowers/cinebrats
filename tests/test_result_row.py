"""The one result row the three film-search lists share.

The top bar's canon search, the top bar's quick-log and the Logger's Single
Film mode all render results from the same two endpoints. They were written
separately and drifted — one listing compact lines while another grew posters
and three-line synopses — so the row is now a single component
(``partials/_result_row.html``, ``window.CBRow``) included once in the chrome.
These tests pin the things that would let them drift again.
"""

import re

import pytest

from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

# Every page that renders one of the three lists.
PAGES_WITH_A_LIST = ["/canon/", "/logger/", "/settings/", "/guide/"]


class TestTheRowIsSharedNotCopied:
    @pytest.mark.parametrize("url", PAGES_WITH_A_LIST)
    def test_the_builder_ships_once_per_page(self, client, url):
        """Included once in the chrome. A second copy is how the lists came
        apart the first time."""
        client.force_login(UserFactory())

        html = client.get(url).content.decode()

        assert html.count("window.CBRow = ") == 1

    def test_all_three_lists_build_their_rows_through_it(self, client):
        """The canon search and the quick-log on any page, plus the Logger's
        Single Film list on /logger."""
        client.force_login(UserFactory())

        canon = client.get("/canon/").content.decode()
        logger = client.get("/logger/").content.decode()

        # The two top-bar modals on any page, plus the canon page's own
        # search, which is a fourth list built through the same row.
        assert canon.count("CBRow.film(") == 3
        assert "CBRow.collection(" in canon  # the canon searches have these
        assert logger.count("CBRow.film(") == 3  # the top bar's two + the Logger's

    def test_no_list_still_has_its_own_row_markup(self, client):
        """The classes the three lists used before they were unified. If one
        comes back, so has the drift."""
        client.force_login(UserFactory())

        html = (
            client.get("/logger/").content.decode()
            + client.get("/canon/").content.decode()
        )

        # Whole class tokens, not substrings: `qlog__in` is the live input
        # and contains `qlog__i`.
        for dead in (
            "cpres__n",
            "cpres__chip",
            "qlog__marks",
            "qlog__canon",
            "l2-res__i",
            "l2-res__canon",
        ):
            assert not re.search(rf"\b{re.escape(dead)}\b", html), f"{dead} is back"

    def test_a_logged_out_page_carries_it_only_where_a_public_list_needs_it(
        self, client
    ):
        """The top bar's lists are member-only, so the row does not ride in a
        logged-out visitor's page — except /canon/, whose own search is open
        to everyone and loads the row for them, once."""
        assert "window.CBRow = " not in client.get("/guide/").content.decode()
        assert client.get("/canon/").content.decode().count("window.CBRow = ") == 1


class TestWhatTheRowPromises:
    def test_the_year_is_the_last_thing_in_the_row(self, client):
        """Every row has one, so it is the column the eye reads down; a mark
        placed after it would shunt it out of line. The builder appends the
        marks before the tail, and markLogged inserts before it too."""
        client.force_login(UserFactory())

        html = client.get("/canon/").content.decode()
        film = html[html.index("film: function (f, i)") : html.index("markLogged:")]

        assert film.index("cbrow__chip") < film.index("cbrow__tail")
        assert film.index("cbrow__seen") < film.index("cbrow__tail")
        assert "meta.insertBefore(tag, meta.querySelector('.cbrow__tail'))" in html

    def test_the_trailing_slot_is_named_for_its_position(self, client):
        """`__tail`, not `__year`: a collection row puts its LENS there. The
        old name made a test pick a collection while looking for a film."""
        client.force_login(UserFactory())

        html = client.get("/canon/").content.decode()

        assert "cbrow__year" not in html
        assert "cbrow__tail" in html

    def test_every_dynamic_value_in_a_row_is_escaped(self, client):
        """A film title is TMDB's text, not ours. The builder has one escape
        helper and every interpolation goes through it."""
        client.force_login(UserFactory())

        html = client.get("/canon/").content.decode()
        builder = html[
            html.index("window.CBRow = ") : html.index(
                "})();", html.index("window.CBRow = ")
            )
        ]

        # every + f.x / + c.x interpolation is wrapped in esc(...)
        raw = re.findall(r"\+\s*(?:f|c)\.\w+", builder)
        assert raw == [], f"unescaped interpolation: {raw}"
        assert builder.count("esc(") >= 6
