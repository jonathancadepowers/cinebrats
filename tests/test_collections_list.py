"""The admin collections list groups collections under a per-Lens header."""

import pytest
from django.urls import reverse

from tests.factories import CollectionFactory, LensFactory


@pytest.mark.django_db
def test_collections_are_grouped_by_lens(staff_client):
    movements = LensFactory(slug="movements", name="Movements")
    lists = LensFactory(slug="lists", name="Lists")
    CollectionFactory(lens=movements, name="Mumblecore")
    CollectionFactory(lens=lists, name="Greatest Films")

    resp = staff_client.get(reverse("siteadmin:collections_list"))
    assert resp.status_code == 200
    body = resp.content.decode()
    # A group header row per lens (colspan header), plus the collections.
    assert 'colspan="6"' in body
    assert "Mumblecore" in body and "Greatest Films" in body
    # Both lens names appear as section headers (uppercased via CSS, text intact).
    assert body.count("Movements") >= 1 and body.count("Lists") >= 1
