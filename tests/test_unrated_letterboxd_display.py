"""A UserFilm logged with no rating (a Letterboxd import that had none) must
render safely where a rating is normally assumed non-null: the profile's
"Films Watched" resonance groups.

(This also covered the Activity tab's "Collections Completed" average, until
that view was removed along with the builder behind it.)
"""

from decimal import Decimal

import pytest
from django.core.cache import cache

from accounts.views import _canon_maps, _home_watched_groups
from tests.factories import FilmFactory, UserFilmFactory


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
