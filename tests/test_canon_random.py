"""The "discover a random collection" slot machine — the shuffle icon + the pool
of not-yet-completed collections it draws from."""

from datetime import date

import pytest
from django.urls import reverse

from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    LensFactory,
    UserFilmFactory,
)


def _stock(lens, name, seen_by=None):
    col = CollectionFactory(lens=lens, name=name)
    cf = CollectionFilmFactory(
        collection=col, film__release_date=date(1965, 1, 1), film__poster_path="/p.jpg"
    )
    if seen_by is not None:
        UserFilmFactory(user=seen_by, film=cf.film)
    return col


@pytest.mark.django_db
class TestRandomCollection:
    def test_shuffle_and_pool_present_with_incomplete_collections(
        self, member, member_client
    ):
        lens = LensFactory(slug="lists", name="Lists")
        for i in range(3):
            _stock(lens, f"List {i}")
        body = member_client.get(reverse("canon_browse")).content.decode()
        assert 'id="random-pool"' in body  # the pool json_script (only when shown)
        assert "List 0" in body  # a real collection is in the pool
        assert '"slug"' in body  # the pool carries per-collection metadata

    def test_hidden_when_every_collection_is_completed(self, member, member_client):
        lens = LensFactory(slug="lists", name="Lists")
        for i in range(3):
            _stock(lens, f"List {i}", seen_by=member)
        body = member_client.get(reverse("canon_browse")).content.decode()
        assert 'id="random-pool"' not in body  # nothing left to discover

    def test_hidden_with_a_single_incomplete_collection(self, member, member_client):
        # A slot machine needs at least two to be worth spinning.
        lens = LensFactory(slug="lists", name="Lists")
        _stock(lens, "Only One")
        body = member_client.get(reverse("canon_browse")).content.decode()
        assert 'id="random-pool"' not in body
