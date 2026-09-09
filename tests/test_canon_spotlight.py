"""My-Goals collection references on /canon link to (scroll to + expand) their
collection's box."""

import pytest
from django.urls import reverse

from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    GoalFactory,
    LensFactory,
)


@pytest.mark.django_db
def test_goal_collection_reference_is_a_link(member, member_client):
    lens = LensFactory(slug="lists", name="Lists")
    col = CollectionFactory(lens=lens, name="Greatest Films", slug="greatest-films")
    CollectionFilmFactory(collection=col, film__poster_path="/p.jpg")
    GoalFactory(user=member, collection=col)
    body = member_client.get(reverse("canon_browse")).content.decode()
    # The collection name in My Goals is a link that scrolls to + expands its box.
    # (The box is a table now; the link class moved with it.)
    assert 'class="gtab__link" href="#greatest-films"' in body
    assert "Greatest Films" in body
