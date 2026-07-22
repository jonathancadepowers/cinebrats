"""Contract tests for the TMDB client — the one external boundary.

Every network call funnels through ``catalog.tmdb._get``; mocking it pins the
*shape* of the TMDB payloads we depend on, so an upstream response change (or a
parsing regression) surfaces here as a red test rather than a production 500.
The suite blocks real sockets, so an accidentally-unmocked call would also fail
loud rather than hit the live API.
"""

from unittest.mock import patch

import pytest

from catalog import tmdb
from catalog.tmdb import TMDBError


@pytest.fixture
def locmem_cache(settings):
    # Isolate the by-id caches (movie_basics / person_imdb) per test.
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "tmdb-contract",
        }
    }
    from django.core.cache import cache

    cache.clear()
    yield cache
    cache.clear()


class TestSearch:
    @patch("catalog.tmdb._get")
    def test_search_movie_returns_results_list(self, m_get):
        m_get.return_value = {"results": [{"id": 1, "title": "A"}]}
        assert tmdb.search_movie("A") == [{"id": 1, "title": "A"}]
        m_get.assert_called_once()

    @patch("catalog.tmdb._get")
    def test_search_movie_passes_year_filter(self, m_get):
        m_get.return_value = {"results": []}
        tmdb.search_movie("A", year=1979)
        assert m_get.call_args.kwargs.get("year") == 1979

    @patch("catalog.tmdb._get")
    def test_search_person_returns_results_list(self, m_get):
        m_get.return_value = {"results": [{"id": 7, "name": "T"}]}
        assert tmdb.search_person("T") == [{"id": 7, "name": "T"}]


class TestMovieBasics:
    @patch("catalog.tmdb._get")
    def test_trims_fields_and_extracts_director(self, m_get, locmem_cache):
        m_get.return_value = {
            "id": 42,
            "title": "Solaris",
            "release_date": "1972-03-20",
            "poster_path": "/p.jpg",
            "credits": {"crew": [{"job": "Director", "name": "Andrei Tarkovsky"}]},
        }
        b = tmdb.movie_basics(42)
        assert b["tmdb_id"] == 42
        assert b["year"] == "1972"
        assert b["director"] == "Andrei Tarkovsky"
        assert b["director_last"] == "Tarkovsky"
        assert b["poster_url"].endswith("/p.jpg")

    @patch("catalog.tmdb._get")
    def test_second_call_is_served_from_cache(self, m_get, locmem_cache):
        m_get.return_value = {"id": 42, "title": "X", "release_date": "2000-01-01"}
        tmdb.movie_basics(42)
        tmdb.movie_basics(42)
        m_get.assert_called_once()  # cached — no second round-trip

    @patch("catalog.tmdb._get")
    def test_returns_none_on_tmdb_error(self, m_get, locmem_cache):
        m_get.side_effect = TMDBError("boom")
        assert tmdb.movie_basics(999) is None


class TestPersonImdb:
    @patch("catalog.tmdb._get")
    def test_resolves_imdb_id_and_caches(self, m_get, locmem_cache):
        m_get.return_value = {"imdb_id": "nm0000095"}
        assert tmdb.person_imdb_id(500) == "nm0000095"
        tmdb.person_imdb_id(500)
        m_get.assert_called_once()

    @patch("catalog.tmdb._get")
    def test_empty_string_on_error(self, m_get, locmem_cache):
        m_get.side_effect = TMDBError("x")
        assert tmdb.person_imdb_id(1) == ""


@pytest.mark.django_db
class TestSyncFilm:
    @patch("catalog.tmdb.wikidata.rotten_tomatoes_slug", return_value="")
    @patch("catalog.tmdb._get")
    def test_creates_film_from_payload(self, m_get, m_wd):
        m_get.return_value = {
            "id": 603,
            "title": "The Matrix",
            "original_title": "The Matrix",
            "release_date": "1999-03-31",
            "poster_path": "/m.jpg",
            "credits": {"crew": [{"job": "Director", "name": "Lana Wachowski"}]},
            "production_countries": [{"name": "United States of America"}],
            "external_ids": {},
        }
        film, created = tmdb.sync_film(603)
        assert created is True
        assert film.tmdb_id == 603
        assert film.release_date.year == 1999
        assert "Lana Wachowski" in film.director

    @patch("catalog.tmdb.wikidata.rotten_tomatoes_slug", return_value="")
    @patch("catalog.tmdb._get")
    def test_refuses_film_with_no_release_date(self, m_get, m_wd):
        # Our ingestion rule: a film with no TMDB release date must hard-fail.
        m_get.return_value = {"id": 1, "title": "X", "release_date": ""}
        with pytest.raises(TMDBError):
            tmdb.sync_film(1)
