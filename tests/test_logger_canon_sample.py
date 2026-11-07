"""The "From the canon" row under the Logger's Single Film search box.

A random handful of canon films, fresh on every page load, drawn locally from
the films we hold — no TMDB call. Films the member has not logged are
preferred; a tile opens the modal by pk, so nothing is ingested.
"""

from unittest.mock import patch

import pytest
from django.urls import reverse

from catalog import views
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    UserFilmFactory,
)

SAMPLE = reverse("logger_canon_sample")


def _canon(n, **over):
    col = CollectionFactory()
    films = [FilmFactory(poster_path=f"/c{i}.jpg", **over) for i in range(n)]
    for f in films:
        CollectionFilmFactory(collection=col, film=f)
    return films


@pytest.mark.django_db
class TestTheCanonRow:
    def test_anonymous_visitor_is_sent_to_sign_in(self, anon_client):
        assert anon_client.get(SAMPLE).status_code in (302, 403)

    def test_one_row_of_canon_films_and_no_tmdb_call(self, member_client):
        _canon(20)
        with patch("catalog.tmdb._get") as m_get:
            r = member_client.get(SAMPLE)
        m_get.assert_not_called()
        assert r.status_code == 200
        rows = r.json()["results"]
        assert len(rows) == views._CANON_SAMPLE_MAX
        assert set(rows[0]) == {"film_id", "tmdb_id", "title", "year", "poster", "seen"}
        assert rows[0]["poster"].startswith("https://image.tmdb.org/t/p/")

    def test_only_canon_films_are_drawn(self, member_client):
        canon = _canon(8)
        FilmFactory(poster_path="/stray.jpg")  # held, but in no collection
        rows = member_client.get(SAMPLE).json()["results"]
        assert {r["film_id"] for r in rows} == {f.pk for f in canon}

    def test_a_film_without_a_poster_is_not_a_tile(self, member_client):
        _canon(3)
        col = CollectionFactory()
        bare = FilmFactory(poster_path=None)
        CollectionFilmFactory(collection=col, film=bare)
        rows = member_client.get(SAMPLE).json()["results"]
        assert bare.pk not in {r["film_id"] for r in rows}
        assert len(rows) == 3

    def test_unlogged_films_are_preferred(self, member, member_client):
        films = _canon(12)
        for f in films[:4]:
            UserFilmFactory(user=member, film=f)
        rows = member_client.get(SAMPLE).json()["results"]
        assert len(rows) == views._CANON_SAMPLE_MAX
        assert all(not r["seen"] for r in rows)

    def test_falls_back_to_the_whole_canon_when_little_is_left(
        self, member, member_client
    ):
        films = _canon(8)
        for f in films[:6]:
            UserFilmFactory(user=member, film=f)
        rows = member_client.get(SAMPLE).json()["results"]
        assert len(rows) == 8
        assert sum(r["seen"] for r in rows) == 6

    def test_the_draw_changes_between_loads(self, member_client):
        _canon(40)
        draws = {
            tuple(r["film_id"] for r in member_client.get(SAMPLE).json()["results"])
            for _ in range(6)
        }
        assert len(draws) > 1

    def test_the_logger_page_carries_the_row(self, member_client):
        body = member_client.get("/logger/").content.decode()
        assert "data-l2-canon-row" in body
        assert "From the canon" in body
