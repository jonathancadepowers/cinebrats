"""The "New in theatres" row under the Logger's Single Film search box.

One row of recent popular films from TMDB Discover, so the pane isn't bare
before a search. The candidate list is cached site-wide (it is the same for
every member); only the seen/canon marks are per-viewer. A tile goes through
``logger_add_film`` like any search hit, so nothing new is tested there.
"""

from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.urls import reverse

from catalog import views
from tests.factories import (
    CollectionFilmFactory,
    FilmFactory,
    UserFilmFactory,
)

NEW = reverse("logger_new_releases")


def _hit(i, **over):
    m = {
        "id": 5000 + i,
        "title": f"Release {i}",
        "release_date": "2026-10-01",
        "poster_path": f"/p{i}.jpg",
    }
    m.update(over)
    return m


@pytest.fixture(autouse=True)
def clear_cache():
    cache.delete(views._NEW_RELEASES_CACHE_KEY)
    yield
    cache.delete(views._NEW_RELEASES_CACHE_KEY)


@pytest.mark.django_db
class TestTheRow:
    def test_anonymous_visitor_is_sent_to_sign_in(self, anon_client):
        assert anon_client.get(NEW).status_code in (302, 403)

    @patch("catalog.tmdb._get")
    def test_one_row_at_most(self, m_get, member_client):
        """Never a wall of suggestions: the row is capped, however many TMDB
        returns."""
        m_get.return_value = {"results": [_hit(i) for i in range(20)]}
        r = member_client.get(NEW)
        assert r.status_code == 200
        rows = r.json()["results"]
        assert len(rows) == views._NEW_RELEASES_MAX
        assert set(rows[0]) == {"tmdb_id", "title", "year", "poster", "seen", "canon"}
        assert rows[0]["poster"].startswith("https://image.tmdb.org/t/p/")
        assert rows[0]["year"] == "2026"

    @patch("catalog.tmdb._get")
    def test_it_asks_discover_for_recent_popular_films(self, m_get, member_client):
        m_get.return_value = {"results": []}
        member_client.get(NEW)
        path, params = m_get.call_args.args[0], m_get.call_args.kwargs
        assert path == "/discover/movie"
        assert params["sort_by"] == "popularity.desc"
        assert "primary_release_date.gte" in params
        assert params["vote_count.gte"] >= 1

    @patch("catalog.tmdb._get")
    def test_a_film_without_a_poster_or_a_date_is_not_offered(
        self, m_get, member_client
    ):
        m_get.return_value = {
            "results": [
                _hit(1, poster_path=None),
                _hit(2, release_date=""),
                _hit(3),
            ]
        }
        rows = member_client.get(NEW).json()["results"]
        assert [r["tmdb_id"] for r in rows] == [5003]

    @patch("catalog.tmdb._get")
    def test_seen_and_canon_are_marked_per_viewer(self, m_get, member, member_client):
        held_seen = FilmFactory(tmdb_id=5001)
        held_canon = FilmFactory(tmdb_id=5002)
        CollectionFilmFactory(film=held_canon)
        UserFilmFactory(user=member, film=held_seen)
        m_get.return_value = {"results": [_hit(1), _hit(2), _hit(3)]}
        rows = {r["tmdb_id"]: r for r in member_client.get(NEW).json()["results"]}
        assert (rows[5001]["seen"], rows[5001]["canon"]) == (True, False)
        assert (rows[5002]["seen"], rows[5002]["canon"]) == (False, True)
        assert (rows[5003]["seen"], rows[5003]["canon"]) == (False, False)

    @patch("catalog.tmdb._get")
    def test_the_tmdb_side_is_cached_across_requests(self, m_get, member_client):
        m_get.return_value = {"results": [_hit(1)]}
        member_client.get(NEW)
        member_client.get(NEW)
        assert m_get.call_count == 1

    @patch("catalog.tmdb._get", side_effect=Exception("down"))
    def test_a_tmdb_outage_degrades_to_an_empty_row(self, m_get, member_client):
        r = member_client.get(NEW)
        assert r.status_code == 200
        assert r.json()["results"] == []

    def test_the_logger_page_carries_the_row(self, member_client):
        body = member_client.get("/logger/").content.decode()
        assert "data-l2-new-row" in body
        assert "New in theatres" in body
