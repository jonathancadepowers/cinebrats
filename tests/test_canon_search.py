"""The /canon search — icon + modal render whenever there's a canon to search."""

import pytest
from django.urls import reverse

from tests.factories import CollectionFactory, CollectionFilmFactory, LensFactory


@pytest.mark.django_db
def test_search_modal_renders_with_collections(member, member_client):
    lens = LensFactory(slug="lists", name="Lists")
    col = CollectionFactory(lens=lens, name="Greatest Films")
    CollectionFilmFactory(collection=col, film__poster_path="/p.jpg")
    body = member_client.get(reverse("canon_browse")).content.decode()
    assert 'id="search-modal"' in body  # the search modal is present
    assert "Search by movement, auteur, list, or film title" in body  # the placeholder
