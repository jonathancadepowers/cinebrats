"""The top bar's search, so it has to answer from any page.

It searches TWO places at once — the collections and films we hold, and TMDB
— which is why the answer now comes from an endpoint rather than an index
shipped inline with every page. Titles only: with TMDB in the same list, a
director's name returned their whole filmography twice over and buried the
thing that was typed.
"""

from unittest.mock import patch

import pytest
from django.core.cache import cache

from catalog.canon_search import build_index, get_index, search
from catalog.models import Film
from catalog.views import _TOP_SEARCH_MAX, _tmdb_half
from scoring.scoring import bump_canon_version
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _no_credits_calls():
    """``top_search`` names the director of every film it does not hold,
    which is a live TMDB call apiece. The suite's socket guard blocks it
    anyway (``movie_directors`` swallows the failure and returns ""), but
    patching it keeps the tests off the network and quick."""
    with patch("catalog.views.movie_directors", return_value=""):
        yield


@pytest.fixture
def movement(db):
    return CollectionFactory(
        lens=LensFactory(slug="movements", name="Movements"), name="New Hollywood"
    )


def _tmdb(*hits):
    """A fake TMDB search payload. The network is blocked in this suite, so
    every test that reaches the endpoint has to say what TMDB returned."""
    return [
        {"id": i, "title": t, "release_date": d, "poster_path": "/p.jpg"}
        for i, t, d in hits
    ]


def _runtimes(**by_id):
    """Stands in for the per-film detail call the short filter makes. Keys are
    TMDB ids (as ``t<id>``, since a kwarg cannot start with a digit)."""
    table = {int(k[1:]): v for k, v in by_id.items()}

    def get(tmdb_id):
        return {"runtime": table.get(tmdb_id, 120)}

    return get


# Every page a signed-in member can reach that renders the site chrome.
MEMBER_PAGES = ["/canon/", "/guide/", "/settings/", "/logger/"]


class TestTheTopBarCarriesIt:
    def test_the_search_control_is_on_every_page(self, client):
        user = UserFactory()
        client.force_login(user)
        for path in [*MEMBER_PAGES, f"/{user.profile_slug}/"]:
            body = client.get(path).content.decode()
            assert 'class="barsearch"' in body, f"no search control on {path}"
            assert "data-cp-overlay" in body, f"no search overlay on {path}"

    def test_no_page_ships_the_index_inline_any_more(self, client):
        """It used to ride on every member page as ~80KB of JSON. The search
        hits TMDB now, so it needs a round trip regardless — and the pages got
        that weight back."""
        user = UserFactory()
        client.force_login(user)
        for path in MEMBER_PAGES:
            assert 'id="canon-search"' not in client.get(path).content.decode(), path

    def test_a_film_result_can_open_its_modal_anywhere(self, client):
        """The result opens the shared film modal, so the modal has to be in
        the chrome too — it used to be included per page."""
        client.force_login(UserFactory())
        for path in MEMBER_PAGES:
            body = client.get(path).content.decode()
            assert 'id="film-modal"' in body, f"no film modal on {path}"
            # and exactly once — the per-page includes were removed, not doubled
            assert body.count('id="film-modal"') == 1, f"two film modals on {path}"

    def test_a_logged_out_visitor_does_not_get_the_control(self, client):
        assert 'class="barsearch"' not in client.get("/canon/").content.decode()


class TestTheIndex:
    def test_it_carries_collections_and_every_film_we_hold(self, movement):
        canon = FilmFactory(title="Stalker")
        CollectionFilmFactory(collection=movement, film=canon)
        loose = FilmFactory(title="In No Collection")
        idx = build_index()

        assert {c["s"] for c in idx["collections"]} >= {movement.slug}
        by_title = {f["t"]: f for f in idx["films"]}
        assert by_title["Stalker"]["i"] == canon.id
        assert by_title["Stalker"]["c"] is True
        # A film outside the canon is INDEXED, not hidden — a member can log
        # anything, and the result says which side of the canon it falls on.
        assert by_title["In No Collection"]["i"] == loose.id
        assert by_title["In No Collection"]["c"] is False

    def test_a_campaign_orphan_is_out_of_the_canon_but_still_findable(self, movement):
        orphan = FilmFactory(title="Orphaned", orphaned_via_campaign=True)
        CollectionFilmFactory(collection=movement, film=orphan)
        entry = next(f for f in build_index()["films"] if f["t"] == "Orphaned")

        assert entry["c"] is False

    def test_it_is_cached_and_released_by_a_canon_bump(self, movement):
        CollectionFilmFactory(collection=movement, film=FilmFactory(title="First"))
        bump_canon_version()
        assert {f["t"] for f in get_index()["films"]} == {"First"}

        # A second film, with no bump: the cached index is still served, which
        # is the point — it is one shared copy, not a per-request query.
        CollectionFilmFactory(collection=movement, film=FilmFactory(title="Second"))
        assert {f["t"] for f in get_index()["films"]} == {"First"}

        bump_canon_version()
        assert {f["t"] for f in get_index()["films"]} == {"First", "Second"}


class TestSearchingWhatWeHold:
    def test_it_matches_titles_only(self, movement):
        wanted = FilmFactory(title="Persona", director="Ingmar Bergman")
        CollectionFilmFactory(collection=movement, film=wanted)

        _cols, films = search("persona")
        assert [f["i"] for f in films] == [wanted.id]
        # The director is no longer a way in — see the module docstring.
        assert search("bergman")[1] == []

    def test_canon_films_lead_and_prefixes_beat_mid_word_matches(self, movement):
        inside = FilmFactory(title="Blue Velvet")
        CollectionFilmFactory(collection=movement, film=inside)
        middle = FilmFactory(title="Betty Blue")
        CollectionFilmFactory(collection=movement, film=middle)
        outside = FilmFactory(title="Blue Steel")  # held, but in no collection

        _cols, films = search("blue")
        assert [f["i"] for f in films] == [inside.id, middle.id, outside.id]

    def test_it_ignores_accents_in_either_direction(self, movement):
        film = FilmFactory(title="Amélie")
        CollectionFilmFactory(collection=movement, film=film)

        assert [f["i"] for f in search("amelie")[1]] == [film.id]
        assert [f["i"] for f in search("amélie")[1]] == [film.id]

    def test_collections_match_by_name(self, movement):
        cols, _films = search("hollywood")
        assert [c["s"] for c in cols] == [movement.slug]


class TestTheEndpoint:
    URL = "/search/"

    def test_it_is_member_only(self, client):
        assert client.get(self.URL, {"q": "blue"}).status_code == 302

    def test_a_short_query_asks_tmdb_nothing(self, client):
        client.force_login(UserFactory())
        with patch("catalog.views.search_movie") as tmdb:
            body = client.get(self.URL, {"q": "a"}).json()
        assert body == {"ok": True, "collections": [], "films": []}
        tmdb.assert_not_called()

    def test_it_merges_what_we_hold_with_tmdb(self, client, movement):
        held = FilmFactory(title="Solaris", tmdb_id=4247)
        CollectionFilmFactory(collection=movement, film=held)
        client.force_login(UserFactory())

        with (
            patch(
                "catalog.views.search_movie",
                return_value=_tmdb(
                    (4247, "Solaris", "1972-03-20"), (1234, "Solaris", "2002-11-27")
                ),
            ),
            patch("catalog.views.get_movie", _runtimes()),
        ):
            films = client.get(self.URL, {"q": "solaris"}).json()["films"]

        # The film we hold comes back ONCE, with its real id — not again as a
        # TMDB hit — and the one we don't comes back with only a tmdb_id.
        assert [(f["id"], f["tmdb_id"], f["canon"]) for f in films] == [
            (held.id, 4247, True),
            (None, 1234, False),
        ]

    def test_a_film_with_no_release_date_is_dropped(self, client):
        """sync_film refuses one, so the row could only ever fail when clicked."""
        client.force_login(UserFactory())
        with (
            patch(
                "catalog.views.search_movie",
                return_value=_tmdb((7, "Undated", ""), (8, "Dated", "1999-01-01")),
            ),
            patch("catalog.views.get_movie", _runtimes()),
        ):
            films = client.get(self.URL, {"q": "date"}).json()["films"]

        assert [f["tmdb_id"] for f in films] == [8]

    def test_a_tmdb_outage_still_answers_with_what_we_hold(self, client, movement):
        held = FilmFactory(title="Stalker")
        CollectionFilmFactory(collection=movement, film=held)
        client.force_login(UserFactory())

        with patch("catalog.views.search_movie", side_effect=RuntimeError("down")):
            body = client.get(self.URL, {"q": "stalker"}).json()

        assert body["ok"] is True
        assert [f["id"] for f in body["films"]] == [held.id]

    def test_collections_come_back_with_their_lens(self, client, movement):
        client.force_login(UserFactory())
        with patch("catalog.views.search_movie", return_value=[]):
            body = client.get(self.URL, {"q": "hollywood"}).json()

        assert body["collections"] == [
            {"name": "New Hollywood", "slug": movement.slug, "lens": "Movement"}
        ]


class TestItOffersFeaturesNotShorts:
    """A title search returns a long tail of making-ofs and featurettes
    alongside the film. TMDB's search payload carries no runtime and no short
    flag, so the only way to tell is to ask each candidate for its details —
    which is what the endpoint does, for a capped number of them."""

    URL = "/search/"

    def test_a_short_is_dropped_and_the_feature_is_kept(self, client):
        client.force_login(UserFactory())
        hits = _tmdb(
            (1, "Mulholland Drive", "2001-05-16"),
            (2, "The Making of Mulholland Drive", "2004-04-02"),
        )
        with (
            patch("catalog.views.search_movie", return_value=hits),
            patch("catalog.views.get_movie", _runtimes(t1=147, t2=24)),
        ):
            films = client.get(self.URL, {"q": "mulholland"}).json()["films"]

        assert [f["tmdb_id"] for f in films] == [1]

    def test_forty_minutes_is_a_short_and_forty_one_is_not(self, client):
        """The Academy's line, so the boundary is worth pinning down."""
        client.force_login(UserFactory())
        hits = _tmdb((1, "Exactly Forty", "1960-01-01"), (2, "One More", "1960-01-01"))
        with (
            patch("catalog.views.search_movie", return_value=hits),
            patch("catalog.views.get_movie", _runtimes(t1=40, t2=41)),
        ):
            films = client.get(self.URL, {"q": "forty"}).json()["films"]

        assert [f["tmdb_id"] for f in films] == [2]

    def test_a_film_tmdb_has_no_runtime_for_is_kept(self, client):
        """Missing data is not evidence that something is a short."""
        client.force_login(UserFactory())
        with (
            patch(
                "catalog.views.search_movie",
                return_value=_tmdb((9, "Unmeasured", "1970-01-01")),
            ),
            patch("catalog.views.get_movie", lambda _id: {"runtime": None}),
        ):
            films = client.get(self.URL, {"q": "unmeasured"}).json()["films"]

        assert [f["tmdb_id"] for f in films] == [9]

    def test_a_failed_detail_call_keeps_the_film(self, client):
        """Losing a real film to a TMDB hiccup is the worse error."""
        client.force_login(UserFactory())

        def boom(_id):
            raise RuntimeError("tmdb down")

        with (
            patch(
                "catalog.views.search_movie",
                return_value=_tmdb((9, "Survivor", "1970-01-01")),
            ),
            patch("catalog.views.get_movie", boom),
        ):
            films = client.get(self.URL, {"q": "survivor"}).json()["films"]

        assert [f["tmdb_id"] for f in films] == [9]

    def test_the_number_of_detail_calls_is_capped(self, client):
        """One call per candidate, so the tail of a common word cannot turn a
        keystroke into fifty of them."""
        client.force_login(UserFactory())
        hits = _tmdb(*[(i, f"Film {i}", "1990-01-01") for i in range(1, 31)])
        with (
            patch("catalog.views.search_movie", return_value=hits),
            patch("catalog.views.get_movie", side_effect=_runtimes()) as detail,
        ):
            client.get(self.URL, {"q": "film"})

        assert detail.call_count == 10


class TestOpeningAFilmWeDoNotHold:
    def test_the_ingest_endpoint_takes_a_bare_tmdb_id(self, client):
        """A TMDB-only result has no film id, so picking it has to create the
        row before the modal can open. That is the Logger's own add endpoint,
        reused — no second ingestion path."""
        user = UserFactory()
        client.force_login(user)
        made = FilmFactory(title="Freshly Ingested", tmdb_id=555)

        with patch("catalog.views.sync_film", return_value=(made, True)) as sync:
            body = client.post("/logger/add/", {"tmdb_id": "555"}).json()

        sync.assert_called_once_with(555)
        assert body["ok"] is True
        assert body["film"]["title"] == "Freshly Ingested"
        assert Film.objects.filter(pk=made.pk).exists()


class TestTheAnswerIsBounded:
    """Both halves are capped, and the TMDB half is capped a second time by
    whatever room the local half left. Without that the two caps add up and a
    common word returns a list nobody scrolls."""

    URL = "/search/"

    def test_the_two_halves_together_never_exceed_the_row_cap(self, client, movement):
        client.force_login(UserFactory())
        for n in range(12):
            CollectionFilmFactory(
                collection=movement, film=FilmFactory(title=f"Drive {n}")
            )
        hits = _tmdb(*[(900 + i, f"Drive extra {i}", "1990-01-01") for i in range(20)])

        with (
            patch("catalog.views.search_movie", return_value=hits),
            patch("catalog.views.get_movie", side_effect=_runtimes()),
        ):
            films = client.get(self.URL, {"q": "drive"}).json()["films"]

        assert len(films) == _TOP_SEARCH_MAX

    def test_tmdb_is_not_asked_at_all_when_there_is_no_room_left(self):
        """No room means no row TMDB returned could be shown, so the call —
        and the ten detail calls behind it — are skipped rather than made and
        then thrown away."""
        with patch("catalog.views.search_movie") as tmdb:
            assert _tmdb_half("drive", set(), 0) == []

        tmdb.assert_not_called()


class TestComingBackFromAFilmModal:
    """Picking a film SUSPENDS the search rather than closing it, so shutting
    the modal puts the same results back. The two partials are wired to each
    other by one event name and nothing else — a rename on either side would
    leave the box hidden with no way back, and nothing would error."""

    EVENT = "cb:film-modal-closed"

    def test_the_modal_announces_its_close_and_the_search_listens(self, client):
        client.force_login(UserFactory())
        html = client.get("/canon/").content.decode()

        assert f"new CustomEvent('{self.EVENT}')" in html
        assert f"addEventListener('{self.EVENT}'" in html

    def test_a_logged_out_visitor_gets_the_modal_but_no_listener(self, client):
        """The search is member chrome, so the event simply goes unheard."""
        html = client.get("/canon/").content.decode()

        assert f"new CustomEvent('{self.EVENT}')" in html
        assert f"addEventListener('{self.EVENT}'" not in html
