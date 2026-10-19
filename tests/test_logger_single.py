"""The Logger's Single Film mode — search all of TMDB, then log one film.

The batch grid can only offer films the canon already holds. Single Film mode
searches TMDB itself, INGESTS whatever you pick (if we don't hold it), and hands
back the standard film-modal payload so logging, rating and dating run through
the same endpoints as everywhere else.

Every TMDB call funnels through ``catalog.tmdb._get``; mocking it pins the
boundary without touching the network (the suite blocks sockets anyway).
"""

from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.urls import reverse

from accounts.models import UserFilm
from catalog.models import Film
from scoring.models import ScoringWeightsVersion, UserScore
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
    UserFilmFactory,
)

SEARCH = reverse("logger_search")
ADD = reverse("logger_add_film")


@pytest.fixture(autouse=True)
def shipped_weights(db):
    """Run on the SHIPPED default weights, where ``base_z`` is 0 and points come
    from the canon and nowhere else.

    A migrated database still carries the legacy ``base_z = 1.0`` row that
    ``apply_canon_only_weights`` moves an environment off (it is a management
    command, not a migration, so the test DB never gets it) — under those
    weights a film in no collection is worth 1.00, which would quietly invert
    what these tests claim. Dropping the rows makes ``current()`` mint the
    defaults, the same setup scoring/tests.py::CanonOnlyScoringTests uses.
    """
    cache.clear()
    ScoringWeightsVersion.objects.all().delete()
    ScoringWeightsVersion.current()


def _canon_collection():
    """A collection under a REAL lens. The scoring weights key off the lens slug
    (movements / auteurs / lists), so a collection under an invented lens carries
    no weight and its films are worth nothing — which would make a "canon film"
    fixture silently score like a non-canon one.
    """
    lens = LensFactory(slug="movements", name="Movements")
    return CollectionFactory(lens=lens)


def _tmdb_movie(tmdb_id=555, title="A Test Film", year="1971"):
    """A TMDB /movie/<id> detail payload, as ``sync_film`` expects it."""
    return {
        "id": tmdb_id,
        "title": title,
        "overview": "Something happens.",
        "release_date": f"{year}-04-01",
        "poster_path": "/p.jpg",
        "runtime": 100,
        "credits": {"crew": [{"job": "Director", "name": "A Director"}]},
        "production_countries": [{"name": "France"}],
        "external_ids": {},
    }


# ── search ────────────────────────────────────────────────────────────────


class TestLoggerSearch:
    def test_anonymous_visitor_is_sent_to_sign_in(self, anon_client):
        """/logger and its endpoints are member-only, so the search is too."""
        resp = anon_client.get(SEARCH, {"q": "solaris"})
        assert resp.status_code == 302

    def test_a_one_character_query_never_reaches_tmdb(self, member_client):
        """Below two characters there is nothing worth an API call."""
        with patch("catalog.tmdb._get") as m_get:
            resp = member_client.get(SEARCH, {"q": "a"})
        assert resp.json() == {"results": []}
        m_get.assert_not_called()

    @patch("catalog.tmdb._get")
    def test_a_row_carries_exactly_what_the_shared_row_shows(
        self, m_get, member_client
    ):
        """The three lists that render this all use one row component
        (``CBRow``), so the payload is its contract: identify the film, and
        say what picking it will do. Nothing else — the poster and the
        synopsis were dropped from the rows, so shipping them would be bytes
        no one renders and a trap for the next reader."""
        m_get.return_value = {
            "results": [
                {
                    "id": 42,
                    "title": "Solaris",
                    "release_date": "1972-03-20",
                    "overview": "A psychologist goes to a space station.",
                    "poster_path": "/sol.jpg",
                }
            ]
        }
        row = member_client.get(SEARCH, {"q": "solaris"}).json()["results"][0]
        assert set(row) == {"tmdb_id", "title", "year", "director", "seen", "canon"}
        assert row["tmdb_id"] == 42
        assert row["title"] == "Solaris"
        assert row["year"] == "1972"
        assert row["seen"] is False
        assert row["canon"] is False

    @patch("catalog.tmdb._get")
    def test_a_film_this_member_has_logged_is_flagged_seen(
        self, m_get, member, member_client
    ):
        """So the list can say "Logged" before you click into it."""
        film = FilmFactory(tmdb_id=42)
        UserFilmFactory(user=member, film=film)
        m_get.return_value = {
            "results": [{"id": 42, "title": "Solaris", "release_date": "1972-03-20"}]
        }
        assert member_client.get(SEARCH, {"q": "solaris"}).json()["results"][0]["seen"]

    @patch("catalog.tmdb._get")
    def test_another_members_log_does_not_flag_it_seen(
        self, m_get, member_client, django_user_model
    ):
        """`seen` is per-viewer: someone else's log must not show as mine."""
        film = FilmFactory(tmdb_id=42)
        UserFilmFactory(film=film)  # a different user
        m_get.return_value = {
            "results": [{"id": 42, "title": "Solaris", "release_date": "1972-03-20"}]
        }
        row = member_client.get(SEARCH, {"q": "solaris"}).json()["results"][0]
        assert row["seen"] is False

    @patch("catalog.tmdb._get")
    def test_a_tmdb_outage_degrades_to_no_results(self, m_get, member_client):
        """A search that can't reach TMDB shows nothing, never an error page."""
        m_get.side_effect = Exception("TMDB is down")
        resp = member_client.get(SEARCH, {"q": "solaris"})
        assert resp.status_code == 200
        assert resp.json()["results"] == []

    @patch("catalog.tmdb._get")
    def test_a_film_with_no_release_date_is_not_offered(self, m_get, member_client):
        """sync_film refuses one (our ingestion rule), so a row for it could only
        ever fail when clicked — it never reaches the list."""
        m_get.return_value = {
            "results": [
                {"id": 1, "title": "Real Film", "release_date": "1960-01-01"},
                {"id": 2, "title": "Undated Thing", "release_date": ""},
                {"id": 3, "title": "No Date Key At All"},
            ]
        }
        titles = [
            r["title"]
            for r in member_client.get(SEARCH, {"q": "film"}).json()["results"]
        ]
        assert titles == ["Real Film"]

    @patch("catalog.tmdb._get")
    def test_results_are_capped(self, m_get, member_client):
        """One screenful — TMDB happily returns twenty."""
        m_get.return_value = {
            "results": [
                {"id": i, "title": f"Film {i}", "release_date": "1970-01-01"}
                for i in range(1, 31)
            ]
        }
        assert len(member_client.get(SEARCH, {"q": "film"}).json()["results"]) == 12


# ── add ───────────────────────────────────────────────────────────────────


class TestLoggerAddFilm:
    def test_anonymous_visitor_is_sent_to_sign_in(self, anon_client):
        resp = anon_client.post(ADD, {"tmdb_id": "42"})
        assert resp.status_code == 302

    def test_get_is_rejected(self, member_client):
        assert member_client.get(ADD).status_code == 405

    def test_a_non_numeric_id_is_a_bad_request(self, member_client):
        resp = member_client.post(ADD, {"tmdb_id": "not-an-id"})
        assert resp.status_code == 400
        assert resp.json()["ok"] is False

    @patch("catalog.tmdb._get")
    def test_a_film_we_do_not_hold_is_ingested(self, m_get, member_client):
        """The whole point of the mode: log anything, canon or not."""
        m_get.return_value = _tmdb_movie(tmdb_id=777, title="Daisies")
        assert not Film.objects.filter(tmdb_id=777).exists()
        resp = member_client.post(ADD, {"tmdb_id": "777"})
        assert resp.status_code == 200
        film = Film.objects.get(tmdb_id=777)
        assert film.title == "Daisies"
        assert film.director == "A Director"
        assert resp.json()["film"]["film_id"] == film.pk

    @patch("catalog.tmdb._get")
    def test_a_film_we_already_hold_keeps_its_pk_and_its_ratings(
        self, m_get, member, member_client
    ):
        """Re-adding must never orphan a rating — the pk is the stable identity
        every UserFilm row hangs off (see the never-delete-a-film rule)."""
        film = FilmFactory(tmdb_id=777, title="Daisies")
        UserFilmFactory(user=member, film=film, rating=Decimal("0.80"))
        m_get.return_value = _tmdb_movie(tmdb_id=777, title="Daisies")
        resp = member_client.post(ADD, {"tmdb_id": "777"})
        assert Film.objects.filter(tmdb_id=777).count() == 1
        assert resp.json()["film"]["film_id"] == film.pk
        assert UserFilm.objects.get(user=member, film=film).rating == Decimal("0.80")

    @patch("catalog.tmdb._get")
    def test_the_payload_reports_what_this_member_already_did(
        self, m_get, member, member_client
    ):
        """Picking a film you've already logged opens its modal in the seen
        state, with your own rating, rather than as a fresh log."""
        film = FilmFactory(tmdb_id=777)
        UserFilmFactory(user=member, film=film, rating=Decimal("0.65"))
        m_get.return_value = _tmdb_movie(tmdb_id=777)
        payload = member_client.post(ADD, {"tmdb_id": "777"}).json()["film"]
        assert payload["seen"] is True
        assert payload["rating"] == "0.65"

    @patch("catalog.tmdb._get")
    def test_a_canon_film_comes_back_with_its_points_and_collections(
        self, m_get, member_client
    ):
        film = FilmFactory(tmdb_id=777, title="Daisies")
        coll = _canon_collection()
        CollectionFilmFactory(film=film, collection=coll)
        m_get.return_value = _tmdb_movie(tmdb_id=777, title="Daisies")
        payload = member_client.post(ADD, {"tmdb_id": "777"}).json()["film"]
        assert Decimal(payload["points"]) > 0
        assert coll.name in payload["collections_json"]

    @patch("catalog.tmdb._get")
    def test_a_film_outside_the_canon_is_worth_nothing(self, m_get, member_client):
        """Points come from the canon and nowhere else."""
        m_get.return_value = _tmdb_movie(tmdb_id=777)
        payload = member_client.post(ADD, {"tmdb_id": "777"}).json()["film"]
        assert payload["points"] == "0.00"
        assert payload["collections_json"] == "[]"

    @patch("catalog.tmdb._get")
    def test_a_film_tmdb_cannot_resolve_is_reported_not_crashed(
        self, m_get, member_client
    ):
        """sync_film refuses a film with no release date (our ingestion rule)."""
        bad = _tmdb_movie(tmdb_id=777)
        bad["release_date"] = ""
        m_get.return_value = bad
        resp = member_client.post(ADD, {"tmdb_id": "777"})
        assert resp.status_code == 502
        assert resp.json()["error"] == "unresolvable"
        assert not Film.objects.filter(tmdb_id=777).exists()


# ── the point of it all: the film can then be logged, and it scores ───────


@pytest.mark.django_db
class TestAddedFilmIsLoggable:
    @patch("catalog.tmdb._get")
    def test_a_canon_film_added_this_way_moves_the_score(
        self, m_get, member, member_client
    ):
        """Single Film mode ingests; the normal log endpoint does the rest, so a
        canon film scores exactly as it would from anywhere else on the site."""
        coll = _canon_collection()
        film = FilmFactory(tmdb_id=777)
        CollectionFilmFactory(film=film, collection=coll)
        # A second, unseen film so logging the first doesn't COMPLETE the
        # collection — the completion bonus is a separate thing, and this test
        # is about one film's own contribution.
        CollectionFilmFactory(collection=coll)
        m_get.return_value = _tmdb_movie(tmdb_id=777)
        added = member_client.post(ADD, {"tmdb_id": "777"}).json()["film"]
        promised = Decimal(added["points"])
        assert promised > 0

        resp = member_client.post(
            reverse("log_film", args=[added["film_id"]]), {"rating": "0.75"}
        )
        assert resp.status_code == 200
        # What the modal promised is what the score actually moved by.
        assert UserScore.objects.get(user=member).total_score == promised

    @patch("catalog.tmdb._get")
    def test_a_newly_ingested_non_canon_film_logs_without_moving_the_score(
        self, m_get, member, member_client
    ):
        """It still becomes a real log — it just earns nothing."""
        m_get.return_value = _tmdb_movie(tmdb_id=777)
        added = member_client.post(ADD, {"tmdb_id": "777"}).json()["film"]
        member_client.post(
            reverse("log_film", args=[added["film_id"]]), {"rating": "0.75"}
        )
        assert UserFilm.objects.filter(user=member, film_id=added["film_id"]).exists()
        assert UserScore.objects.get(user=member).total_score == Decimal("0.0000")
