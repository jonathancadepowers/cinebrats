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
        body = member_client.get(reverse("canon_browse")).content.decode()
        # (the JS always references [data-cfilter]; the control markup does not
        # appear — assert on the rendered element, not the script.)
        assert 'class="cfilter"' not in body  # no funnel under the threshold

    def test_shown_at_five_with_per_card_data(self, member_client):
        lens = LensFactory(slug="auteurs", name="Auteurs")
        for i in range(5):  # threshold is 5+
            _auteur_collection(lens, f"Person {i}")
        body = member_client.get(reverse("canon_browse")).content.decode()
        assert 'class="cfilter"' in body  # the funnel control renders
        assert "1960s" in body  # decade chip from the films' release years
        # per-collection filter/sort data is stamped on each card
        assert "data-sort-name=" in body
        assert "data-min-year=" in body
        # data for the Release Date / Add Date sorts + the Almost-completed filter
        assert "data-avg-year=" in body
        assert "data-created=" in body
        assert "data-remaining=" in body
        # the director filter was removed
        assert "data-cf-directors" not in body

    def test_panel_has_release_add_date_sorts_and_almost_completed(self, member_client):
        lens = LensFactory(slug="auteurs", name="Auteurs")
        for i in range(5):
            _auteur_collection(lens, f"Person {i}")
        body = member_client.get(reverse("canon_browse")).content.decode()
        assert 'data-val="release"' in body  # Release Date sort option
        assert 'data-val="added"' in body  # Add Date sort option
        assert "data-cf-almostdone" in body  # Almost-completed filter toggle

    def test_auteurs_colls_carry_lens_marker_for_az_bar(self, member_client):
        # The A–Z jump bar JS finds the auteurs container via data-lens="auteurs".
        lens = LensFactory(slug="auteurs", name="Auteurs")
        for i in range(5):
            _auteur_collection(lens, f"Person {i}")
        body = member_client.get(reverse("canon_browse")).content.decode()
        assert 'data-lens="auteurs"' in body

    def test_empty_state_markup_present_per_lens(self, member_client):
        # Each Lens box carries a hidden empty-state (shown client-side when a
        # filter leaves no collections) with a link that reopens the filter.
        lens = LensFactory(slug="auteurs", name="Auteurs")
        _auteur_collection(lens, "Person 0")
        body = member_client.get(reverse("canon_browse")).content.decode()
        assert "data-colls-empty" in body  # the per-lens empty-state element
        assert "data-cf-reopen" in body  # its reopen-the-filter link
