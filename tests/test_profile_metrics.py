"""Profile top-row metrics after the cinephilia-tiers (standing) removal: the
tier/standing metric is gone, and a new "% of Canon Films Seen" metric occupies
the far-right slot of the top row."""

import pytest

from tests.factories import (
    CollectionFilmFactory,
    FilmFactory,
    UserFactory,
    UserFilmFactory,
)


@pytest.mark.django_db
class TestProfileMetrics:
    def _profile_with_half_the_canon(self):
        # a 2-film canon; the owner has seen exactly one → 50% of canon seen
        owner = UserFactory(profile_slug="metrics-owner", profile_private=False)
        seen = FilmFactory()
        unseen = FilmFactory()
        CollectionFilmFactory(film=seen)
        CollectionFilmFactory(film=unseen)
        UserFilmFactory(user=owner, film=seen)
        return owner

    def test_canon_films_pct_metric_shown(self, client):
        owner = self._profile_with_half_the_canon()
        body = client.get(f"/{owner.profile_slug}/").content.decode()
        assert "% of Canon Films Seen" in body
        assert "50%" in body  # 1 of 2 canon films
        # the retained "% of Max Score" metric is still there
        assert "% of Max Score Achieved" in body

    def test_standing_tier_metric_removed(self, client):
        owner = self._profile_with_half_the_canon()
        body = client.get(f"/{owner.profile_slug}/").content.decode()
        # the named-tier / standing metric and its markup are gone
        assert "metric--tier" not in body
        assert "metric__tier" not in body
        assert "Ahead of" not in body
        assert "Standing" not in body
