"""The admin collections list groups collections under a per-Lens header."""

from datetime import datetime, timezone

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


@pytest.mark.django_db
def test_added_column_replaces_description(staff_client):
    lens = LensFactory(slug="lists", name="Lists")
    CollectionFactory(lens=lens, name="Noirs", description="A long editorial blurb.")
    body = staff_client.get(reverse("siteadmin:collections_list")).content.decode()
    assert "<th>Added</th>" in body  # the new column header
    assert "<th>Description</th>" not in body  # description column dropped
    assert 'data-localtime="date"' in body  # the added date renders browser-local


@pytest.mark.django_db
def test_newest_collection_sorts_first_within_lens(staff_client):
    lens = LensFactory(slug="auteurs", name="Auteurs")
    old = CollectionFactory(lens=lens, name="Older Auteur")
    new = CollectionFactory(lens=lens, name="Newer Auteur")
    # created_at is editable=False, so set it explicitly to pin the order
    old.created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
    old.save(update_fields=["created_at"])
    new.created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    new.save(update_fields=["created_at"])

    body = staff_client.get(reverse("siteadmin:collections_list")).content.decode()
    # newest-first: "Newer Auteur" appears before "Older Auteur" in the rendered rows
    assert body.index("Newer Auteur") < body.index("Older Auteur")
