"""A UserFilm logged with no rating (a Letterboxd import that had none) must
render safely everywhere ratings are normally assumed non-null: the profile's
"Films Watched" resonance groups and the "Collections Completed" average.
"""

from decimal import Decimal

import pytest
from django.core.cache import cache

from accounts.views import _canon_maps, _home_completions, _home_watched_groups
from tests.factories import (
    CollectionFilmFactory,
    FilmFactory,
    UserFilmFactory,
)


@pytest.fixture(autouse=True)
def _clear_canon_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.mark.django_db
class TestHomeWatchedGroupsWithNoRating:
    def test_an_unrated_film_lands_in_its_own_trailing_group(self, member):
        rated_film = FilmFactory(title="Rated Film")
        unrated_film = FilmFactory(title="Unrated Film")
        UserFilmFactory(user=member, film=rated_film, rating=Decimal("0.80"))
        UserFilmFactory(user=member, film=unrated_film, rating=None)

        groups = _home_watched_groups(member, _canon_maps())

        phrases = [g["phrase"] for g in groups]
        assert "Deep Resonance" in phrases
        assert "Not Yet Rated" in phrases
        unrated_group = next(g for g in groups if g["phrase"] == "Not Yet Rated")
        assert unrated_group["total"] == 1
        assert unrated_group["films"][0]["title"] == "Unrated Film"
        assert unrated_group["films"][0]["rating"] == ""

    def test_no_unrated_films_means_no_trailing_group(self, member):
        film = FilmFactory()
        UserFilmFactory(user=member, film=film, rating=Decimal("0.50"))

        groups = _home_watched_groups(member, _canon_maps())

        assert "Not Yet Rated" not in [g["phrase"] for g in groups]


@pytest.mark.django_db
class TestHomeCompletionsAverageWithNoRating:
    def test_average_excludes_unrated_members(self, member):
        collection = CollectionFilmFactory().collection
        f1, f2 = FilmFactory(), FilmFactory()
        CollectionFilmFactory(collection=collection, film=f1)
        CollectionFilmFactory(collection=collection, film=f2)
        UserFilmFactory(user=member, film=f1, rating=Decimal("0.60"))
        UserFilmFactory(user=member, film=f2, rating=None)
        seen_ids = {f1.id, f2.id} | {cf.film_id for cf in collection.memberships.all()}

        rows = _home_completions(member, seen_ids, _canon_maps())

        row = next(r for r in rows if r["slug"] == collection.slug)
        assert row["avg"] == "0.60"
        assert row["avg_band"] == "mid"

    def test_an_all_unrated_completion_shows_no_average(self, member):
        collection = CollectionFilmFactory().collection
        f1 = FilmFactory()
        CollectionFilmFactory(collection=collection, film=f1)
        UserFilmFactory(user=member, film=f1, rating=None)
        seen_ids = {f1.id} | {cf.film_id for cf in collection.memberships.all()}

        rows = _home_completions(member, seen_ids, _canon_maps())

        row = next(r for r in rows if r["slug"] == collection.slug)
        assert row["avg"] == ""
        assert row["avg_band"] == "unrated"
