"""The per-Lens collection filter/sort on /canon — shown only when a Lens has
more than 10 collections, and carrying the per-collection filter data."""

from datetime import date

import pytest
from django.urls import reverse

from tests.factories import CollectionFactory, CollectionFilmFactory, LensFactory


def _auteur_collection(lens, name, director="Alice Smith", year=1965):
    col = CollectionFactory(lens=lens, name=name)
    CollectionFilmFactory(
        collection=col,
        film__director=director,
        film__release_date=date(year, 1, 1),
        film__poster_path="/p.jpg",
    )
    return col


@pytest.mark.django_db
class TestCanonCollectionFilter:
    def test_hidden_under_five_collections(self, member_client):
        lens = LensFactory(slug="auteurs", name="Auteurs")
        for i in range(4):
            _auteur_collection(lens, f"Person {i}")
        body = member_client.get(reverse("canon")).content.decode()
        # (the JS always references [data-cfilter]; the control markup does not
        # appear — assert on the rendered element, not the script.)
        assert 'class="cfilter"' not in body  # no funnel under the threshold

    def test_shown_at_five_with_per_card_data(self, member_client):
        lens = LensFactory(slug="auteurs", name="Auteurs")
        for i in range(5):  # threshold is 5+
            _auteur_collection(lens, f"Person {i}")
        body = member_client.get(reverse("canon")).content.decode()
        assert 'class="cfilter"' in body  # the funnel control renders
        assert "1960s" in body  # decade chip from the films' release years
        # per-collection filter/sort data is stamped on each card
        assert "data-sort-name=" in body
        assert "data-min-year=" in body
        # the director filter was removed
        assert "data-cf-directors" not in body
