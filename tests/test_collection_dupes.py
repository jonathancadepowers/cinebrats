"""Creating a Movement/Auteur collection with a name that already exists in that
lens is refused before any build kicks off."""

from unittest import mock

import pytest
from django.urls import reverse

from tests.factories import CollectionFactory, LensFactory

NEW = "siteadmin:collection_create"


@pytest.mark.django_db
class TestCollectionDuplicateName:
    def test_duplicate_movement_name_is_rejected(self, staff_client):
        lens = LensFactory(slug="movements", name="Movements")
        CollectionFactory(lens=lens, name="French New Wave")
        with mock.patch("ai.pipeline.start_collection_build_async") as start:
            resp = staff_client.post(
                reverse(NEW),
                {
                    "lens": "movements",
                    "movements__name": "french new wave",  # case-insensitive match
                    "movements__definition": "A wave of French films.",
                },
            )
        assert resp.status_code == 200  # re-renders the form, not a redirect to build
        assert b"already exists" in resp.content
        start.assert_not_called()

    def test_duplicate_auteur_name_is_rejected(self, staff_client):
        lens = LensFactory(slug="auteurs", name="Auteurs")
        CollectionFactory(lens=lens, name="Agnès Varda")
        with mock.patch("ai.pipeline.start_collection_build_async") as start:
            resp = staff_client.post(
                reverse(NEW),
                {"lens": "auteurs", "auteurs__name": "Agnès Varda"},
            )
        assert resp.status_code == 200
        assert b"already exists" in resp.content
        start.assert_not_called()

    def test_unique_movement_name_proceeds(self, staff_client):
        LensFactory(slug="movements", name="Movements")
        fake = mock.Mock(pk=42)
        with mock.patch(
            "ai.pipeline.start_collection_build_async", return_value=fake
        ) as start:
            resp = staff_client.post(
                reverse(NEW),
                {
                    "lens": "movements",
                    "movements__name": "Mumblecore",
                    "movements__definition": "Broke twentysomethings, cheap cameras.",
                },
            )
        assert resp.status_code == 302  # off to the build page
        start.assert_called_once()

    def test_same_name_in_a_different_lens_is_allowed(self, staff_client):
        # A List and a Movement may share a name — the guard is per-lens.
        list_lens = LensFactory(slug="lists", name="Lists")
        CollectionFactory(lens=list_lens, name="Noir")
        LensFactory(slug="movements", name="Movements")
        fake = mock.Mock(pk=7)
        with mock.patch(
            "ai.pipeline.start_collection_build_async", return_value=fake
        ) as start:
            resp = staff_client.post(
                reverse(NEW),
                {
                    "lens": "movements",
                    "movements__name": "Noir",  # same name, different lens → ok
                    "movements__definition": "Shadows and doom.",
                },
            )
        assert resp.status_code == 302
        start.assert_called_once()
