"""The top bar's quick-log — the + beside the search ring.

Logging a film you have just seen is the thing a member does most, and until
this existed it meant going to /logger first. The control rides in the site
chrome, so it works from any page; picking a result reuses the Logger's own
two endpoints, which is what makes a film logged from here score exactly as
one logged there.
"""

from unittest.mock import patch

import pytest

from catalog.views import _DIRECTOR_LOOKUP_MAX
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
    UserFactory,
    UserFilmFactory,
)


@pytest.fixture(autouse=True)
def _no_credits_calls():
    """The director lookup is a live TMDB call per unheld film. Blocked by
    the suite's socket guard anyway (``movie_directors`` swallows it and
    returns ""), but patched so the tests neither depend on that nor spend
    the time; the cases that care about it patch it themselves."""
    with patch("catalog.views.movie_directors", return_value=""):
        yield


def _hits(*tmdb_ids):
    """A fake TMDB search payload. The network is blocked in this suite, so
    every test that reaches the endpoint has to say what TMDB returned."""
    return [
        {
            "id": i,
            "title": f"Film {i}",
            "release_date": "1990-01-01",
            "overview": "",
            "poster_path": "/p.jpg",
        }
        for i in tmdb_ids
    ]


pytestmark = pytest.mark.django_db

# Every page a signed-in member can reach that renders the site chrome.
MEMBER_PAGES = ["/canon/", "/guide/", "/settings/", "/logger/"]


class TestTheControlIsInTheChrome:
    @pytest.mark.parametrize("url", MEMBER_PAGES)
    def test_the_plus_is_on_every_page(self, client, url):
        client.force_login(UserFactory())

        html = client.get(url).content.decode()

        assert "data-ql-open" in html
        assert "data-ql-overlay" in html

    def test_it_sits_before_the_search_ring(self, client):
        """Ahead of search in the bar's cluster because it is the more
        frequent act, not because it is more important."""
        client.force_login(UserFactory())

        html = client.get("/canon/").content.decode()

        assert html.index("data-ql-open") < html.index("data-cp-search")

    def test_a_logged_out_visitor_does_not_get_it(self, client):
        """It is member chrome, and both endpoints behind it are member-only."""
        html = client.get("/canon/").content.decode()

        assert "data-ql-open" not in html
        assert "data-ql-overlay" not in html


class TestTheEndpointsBehindItAreMemberOnly:
    """The control is new but the endpoints are not — it reuses the Logger's,
    deliberately, so there is one ingestion path and one scoring path."""

    def test_the_search_turns_an_anonymous_visitor_away(self, client):
        assert client.get("/logger/search/", {"q": "blue"}).status_code in (302, 403)

    def test_the_ingest_turns_an_anonymous_visitor_away(self, client):
        assert client.post("/logger/add/", {"tmdb_id": "1"}).status_code in (302, 403)


class TestTheToastItReportsThrough:
    def test_cbtoast_is_actually_defined(self, client):
        """Regression: six call sites across the site were written against
        `window.CBToast` and guarded with `if (window.CBToast)`, but nothing
        ever defined it — so every one of those messages, mostly failure
        notices, silently did nothing."""
        client.force_login(UserFactory())

        html = client.get("/canon/").content.decode()

        assert "window.CBToast = " in html

    def test_it_is_defined_for_logged_out_visitors_too(self, client):
        """Guest mode calls it as well, so it cannot live behind the
        member-only chrome."""
        html = client.get("/canon/").content.decode()

        assert "window.CBToast = " in html


class TestWhatAResultRowSays:
    """Two things decide what picking a row will mean, so both are on it
    before you click: whether the film scores, and whether you already
    logged it."""

    URL = "/logger/search/"

    def test_a_canon_film_is_marked_and_a_non_canon_one_is_not(self, client):
        """ONLY the canon case is marked. A chip reading "not in canon" on
        every other row would be a label on the default."""
        user = UserFactory()
        client.force_login(user)
        lens = LensFactory(slug="movements", name="Movements")
        inside = FilmFactory(title="Inside", tmdb_id=11)
        CollectionFilmFactory(collection=CollectionFactory(lens=lens), film=inside)
        FilmFactory(title="Outside", tmdb_id=22)

        with patch("catalog.views.search_movie", return_value=_hits(11, 22)):
            rows = client.get(self.URL, {"q": "side"}).json()["results"]

        by_id = {r["tmdb_id"]: r for r in rows}
        assert by_id[11]["canon"] is True
        assert by_id[22]["canon"] is False

    def test_a_film_tmdb_has_but_we_do_not_hold_is_not_canon(self, client):
        """There is no Film row at all, so it cannot be in any collection."""
        client.force_login(UserFactory())

        with patch("catalog.views.search_movie", return_value=_hits(999)):
            rows = client.get(self.URL, {"q": "whatever"}).json()["results"]

        assert rows[0]["canon"] is False

    def test_a_campaign_orphan_is_held_but_out_of_the_canon(self, client):
        """The canon index is the authority, not "do we have the film" —
        a film a campaign orphaned is excluded from the canon everywhere."""
        user = UserFactory()
        client.force_login(user)
        lens = LensFactory(slug="movements", name="Movements")
        film = FilmFactory(title="Dropped", tmdb_id=33, orphaned_via_campaign=True)
        CollectionFilmFactory(collection=CollectionFactory(lens=lens), film=film)

        with patch("catalog.views.search_movie", return_value=_hits(33)):
            rows = client.get(self.URL, {"q": "dropped"}).json()["results"]

        assert rows[0]["canon"] is False

    def test_a_film_you_have_logged_says_so(self, client):
        """So a second rating is a deliberate re-rate rather than a
        surprise — and the row is the way in to changing it."""
        user = UserFactory()
        client.force_login(user)
        mine = FilmFactory(title="Mine", tmdb_id=44)
        UserFilmFactory(user=user, film=mine)
        FilmFactory(title="Theirs", tmdb_id=55)

        with patch("catalog.views.search_movie", return_value=_hits(44, 55)):
            rows = client.get(self.URL, {"q": "film"}).json()["results"]

        by_id = {r["tmdb_id"]: r for r in rows}
        assert by_id[44]["seen"] is True
        assert by_id[55]["seen"] is False

    def test_another_members_log_is_not_reflected_in_yours(self, client):
        user, other = UserFactory(), UserFactory()
        film = FilmFactory(title="Shared", tmdb_id=66)
        UserFilmFactory(user=other, film=film)
        client.force_login(user)

        with patch("catalog.views.search_movie", return_value=_hits(66)):
            rows = client.get(self.URL, {"q": "shared"}).json()["results"]

        assert rows[0]["seen"] is False


class TestPickingARowLandsOnTheRating:
    def test_the_modal_is_opened_expanded(self, client):
        """You reached the film from a box called "Log a film", so acting on
        it is the intent — the rating panel opens with it rather than behind
        one more click. For a film already logged that panel arrives preset
        with the stored rating and watch date and a "Save Changes" button,
        which is what makes the LOGGED chip a route rather than a dead end.
        """
        client.force_login(UserFactory())

        html = client.get("/canon/").content.decode()

        assert "openPayload(j.film, { expand: true })" in html


class TestARowNamesTheDirector:
    """The synopsis is gone from the result rows. Three lines of plot on a
    row you are only identifying a film in crowded out the one fact that
    actually separates two films of the same name.
    """

    URL = "/logger/search/"

    def test_a_film_we_hold_names_its_director_without_a_tmdb_call(self, client):
        """Most rows cost nothing: we already stored it."""
        client.force_login(UserFactory())
        FilmFactory(title="Held", tmdb_id=77, director="Chantal Akerman")

        with (
            patch("catalog.views.search_movie", return_value=_hits(77)),
            patch("catalog.views.movie_directors") as lookup,
        ):
            rows = client.get(self.URL, {"q": "held"}).json()["results"]

        assert rows[0]["director"] == "Chantal Akerman"
        lookup.assert_not_called()

    def test_a_film_we_do_not_hold_costs_one_credits_call(self, client):
        """TMDB's search payload carries no director, so there is no cheaper
        way to name one."""
        client.force_login(UserFactory())

        with (
            patch("catalog.views.search_movie", return_value=_hits(88)),
            patch("catalog.views.movie_directors", return_value="Agnès Varda") as c,
        ):
            rows = client.get(self.URL, {"q": "cleo"}).json()["results"]

        assert rows[0]["director"] == "Agnès Varda"
        c.assert_called_once_with(88)

    def test_a_director_lookup_that_fails_leaves_the_row_standing(self, client):
        """A row with no director is still a row you can pick — the search
        must not fail over a missing credit."""
        client.force_login(UserFactory())

        with (
            patch("catalog.views.search_movie", return_value=_hits(99)),
            patch("catalog.views.movie_directors", return_value=""),
        ):
            rows = client.get(self.URL, {"q": "obscure"}).json()["results"]

        assert rows[0]["director"] == ""
        assert rows[0]["title"]

    def test_the_lookups_are_capped(self, client):
        """One per row we do not hold, and no more — a common word must not
        turn one keystroke into fifty round trips."""
        client.force_login(UserFactory())
        hits = _hits(*range(200, 240))

        with (
            patch("catalog.views.search_movie", return_value=hits),
            patch("catalog.views.movie_directors", return_value="X") as c,
        ):
            client.get(self.URL, {"q": "common"})

        # The result list is capped at 12, so the lookups are too.
        assert c.call_count <= _DIRECTOR_LOOKUP_MAX


class TestTheWayBackToTheResults:
    """Both top-bar modals HIDE rather than close when they open a film, and
    the film modal shows a breadcrumb naming the one you came from. Closing
    it any way at all — the crumb, the ✕, the backdrop, Escape — puts the
    same results back, with the same query and rows: nothing is re-fetched,
    so the list cannot come back different from the one you picked from.
    """

    def test_the_film_modal_ships_a_breadcrumb_hidden_by_default(self, client):
        """Hidden unless a caller armed it — a film opened from a tile must
        show no trail back to a list the member never came from."""
        client.force_login(UserFactory())

        html = client.get("/canon/").content.decode()

        assert "data-fm-back" in html
        assert '<button type="button" class="fmcrumb" data-fm-back hidden>' in html

    def test_both_modals_arm_the_same_wording(self, client):
        """One phrase for both paths: the crumb answers "where does this go",
        and from either modal the answer is the results you just left."""
        client.force_login(UserFactory())

        html = client.get("/canon/").content.decode()

        assert html.count("CBFilmModal.setReturn('Return to search results')") == 2

    def test_closing_clears_the_crumb_for_the_next_film(self, client):
        """Armed per-open. Without this, a modal opened from a tile later
        would inherit a trail back to a list long since left."""
        client.force_login(UserFactory())

        html = client.get("/canon/").content.decode()

        assert "setReturn('');" in html

    def test_both_modals_suspend_rather_than_close(self, client):
        """Keeping the rendered rows is what makes the trip back free."""
        client.force_login(UserFactory())

        html = client.get("/canon/").content.decode()

        # one resume listener per modal, both deferred a tick — see below
        assert html.count("cb:film-modal-closed") >= 3

    def test_the_resume_is_deferred_a_tick(self, client):
        """Both modals and the film modal listen for Escape on `document`.
        Un-hiding inside that same event let the modal's own Escape handler,
        still to run on it, see an open box and close it again — the results
        blinked back and vanished."""
        client.force_login(UserFactory())

        html = client.get("/canon/").content.decode()

        assert html.count("setTimeout(resume, 0)") == 2
