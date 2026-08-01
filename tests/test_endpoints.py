"""Integration tests for the write / JSON endpoints (Django test client).

The user-facing AJAX surface: log/unlog a film, toggle a goal, edit the Top Ten,
and the TMDB-backed lookups (mocked at the view's import boundary). Asserts on
the JSON contract, status codes, method/auth guards, and the guard rails
(rating range, goal cap, duplicate favorites).
"""

from unittest.mock import patch

import pytest

from tests.factories import CollectionFactory, FilmFactory

REDIRECT = (301, 302)


@pytest.mark.django_db
class TestLogFilm:
    def test_log_creates_and_returns_score(self, member_client):
        film = FilmFactory()
        r = member_client.post(f"/films/{film.id}/log/", {"rating": "0.75"})
        assert r.status_code == 200
        d = r.json()
        assert d["ok"] is True
        assert d["created"] is True
        assert d["rating"] == "0.75"
        assert d["log_count"] == 1
        assert "score" in d and "pct" in d  # live figures pushed to the page

    def test_relog_updates_rating_without_recreating(self, member_client):
        film = FilmFactory()
        member_client.post(f"/films/{film.id}/log/", {"rating": "0.75"})
        r = member_client.post(f"/films/{film.id}/log/", {"rating": "0.20"})
        assert r.json()["created"] is False

    @pytest.mark.parametrize("bad", ["abc", "2", "-0.5", ""])
    def test_out_of_range_or_garbage_rating_is_400(self, member_client, bad):
        film = FilmFactory()
        r = member_client.post(f"/films/{film.id}/log/", {"rating": bad})
        assert r.status_code == 400
        assert r.json()["error"] == "bad_rating"

    def test_get_is_405(self, member_client):
        film = FilmFactory()
        assert member_client.get(f"/films/{film.id}/log/").status_code == 405

    def test_anon_redirected(self, anon_client):
        film = FilmFactory()
        r = anon_client.post(f"/films/{film.id}/log/", {"rating": "0.5"})
        assert r.status_code in REDIRECT

    def test_unknown_film_is_404(self, member_client):
        assert (
            member_client.post("/films/999999/log/", {"rating": "0.5"}).status_code
            == 404
        )


@pytest.mark.django_db
class TestUnlogFilm:
    def test_unlog_after_log(self, member_client):
        film = FilmFactory()
        member_client.post(f"/films/{film.id}/log/", {"rating": "0.5"})
        r = member_client.post(f"/films/{film.id}/unlog/")
        assert r.status_code == 200
        assert r.json()["ok"] is True

    def test_unlog_unseen_is_noop_ok(self, member_client):
        film = FilmFactory()
        r = member_client.post(f"/films/{film.id}/unlog/")
        assert r.status_code == 200
        assert r.json()["ok"] is True


@pytest.mark.django_db
class TestToggleGoal:
    def test_add_then_remove(self, member_client):
        col = CollectionFactory()
        r = member_client.post(f"/goals/{col.id}/toggle/")
        d = r.json()
        assert d["ok"] is True
        assert d["in_goals"] is True
        assert d["slot"] == 1
        r2 = member_client.post(f"/goals/{col.id}/toggle/")
        assert r2.json()["in_goals"] is False

    def test_cap_of_three_enforced(self, member_client):
        cols = [CollectionFactory() for _ in range(4)]
        for c in cols[:3]:
            assert (
                member_client.post(f"/goals/{c.id}/toggle/").json()["in_goals"] is True
            )
        r = member_client.post(f"/goals/{cols[3].id}/toggle/")
        assert r.status_code == 409
        assert r.json()["error"] == "limit"
        assert r.json()["max"] == 3


@pytest.mark.django_db
class TestFavorites:
    @patch("accounts.views.movie_basics")
    def test_set_places_film_in_slot(self, m_basics, member_client):
        m_basics.return_value = {"tmdb_id": 42, "title": "Solaris", "year": "1972"}
        r = member_client.post("/favorites/set/", {"position": "1", "tmdb_id": "42"})
        assert r.status_code == 200
        d = r.json()
        assert d["ok"] is True
        assert d["position"] == 1
        assert d["film"]["title"] == "Solaris"

    @patch("accounts.views.movie_basics")
    def test_set_rejects_bad_position(self, m_basics, member_client):
        r = member_client.post("/favorites/set/", {"position": "0", "tmdb_id": "42"})
        assert r.status_code == 400
        assert r.json()["error"] == "bad_position"

    @patch("accounts.views.movie_basics")
    def test_set_unresolved_id_is_404(self, m_basics, member_client):
        m_basics.return_value = None
        r = member_client.post("/favorites/set/", {"position": "1", "tmdb_id": "999"})
        assert r.status_code == 404
        assert r.json()["error"] == "unresolved"

    @patch("accounts.views.movie_basics")
    def test_set_duplicate_is_409(self, m_basics, member_client):
        m_basics.return_value = {"tmdb_id": 42, "title": "x", "year": ""}
        member_client.post("/favorites/set/", {"position": "1", "tmdb_id": "42"})
        r = member_client.post("/favorites/set/", {"position": "2", "tmdb_id": "42"})
        assert r.status_code == 409
        assert r.json()["error"] == "duplicate"

    def test_clear_slot(self, member_client):
        r = member_client.post("/favorites/clear/", {"position": "1"})
        assert r.status_code == 200
        assert r.json()["ok"] is True

    @patch("accounts.views.search_movie")
    def test_search_shapes_results(self, m_search, member_client):
        m_search.return_value = [
            {
                "id": 42,
                "title": "Stalker",
                "release_date": "1979-05-25",
                "poster_path": "/p.jpg",
            }
        ]
        r = member_client.get("/favorites/search/", {"q": "stalker"})
        res = r.json()["results"]
        assert res[0]["tmdb_id"] == 42
        assert res[0]["year"] == "1979"
        assert res[0]["poster_url"].endswith("/p.jpg")

    def test_search_short_query_returns_empty(self, member_client):
        r = member_client.get("/favorites/search/", {"q": "a"})
        assert r.json()["results"] == []


@pytest.mark.django_db
class TestPersonLookup:
    @patch("accounts.views.search_person")
    def test_person_search_shapes_results(self, m, member_client):
        m.return_value = [
            {
                "id": 7,
                "name": "Andrei Tarkovsky",
                "known_for": [{"title": "Solaris"}],
                "profile_path": "/a.jpg",
            }
        ]
        r = member_client.get("/settings/person-search/", {"q": "tark"})
        res = r.json()["results"]
        assert res[0]["tmdb_id"] == 7
        assert res[0]["name"] == "Andrei Tarkovsky"
        assert "Solaris" in res[0]["known_for"]

    @patch("accounts.views.person_imdb_id")
    def test_person_imdb_ok(self, m, member_client):
        m.return_value = "nm0001789"
        r = member_client.get("/settings/person-imdb/", {"tmdb_id": "7"})
        assert r.json() == {"ok": True, "imdb_id": "nm0001789"}

    @patch("accounts.views.person_imdb_id")
    def test_person_imdb_unresolved_is_404(self, m, member_client):
        m.return_value = ""
        r = member_client.get("/settings/person-imdb/", {"tmdb_id": "7"})
        assert r.status_code == 404


@pytest.mark.django_db
class TestOnboarding:
    def test_dismiss_sets_terminal_state(self, member, member_client):
        r = member_client.post(
            "/onboarding/dismiss/", HTTP_X_REQUESTED_WITH="XMLHttpRequest"
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True
        member.refresh_from_db()
        assert member.onboarding_state == 3  # terminal (welcome toast dismissed)
