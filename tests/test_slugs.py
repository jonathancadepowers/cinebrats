"""Slugs are internal plumbing: auto-minted from the name on create (never
regenerated), and never shown or edited on the /admin console."""

import pytest
from django.urls import reverse

from catalog.models import Collection, Lens
from tests.factories import CollectionFactory, LensFactory


@pytest.mark.django_db
class TestAutoSlug:
    def test_lens_slug_minted_from_name(self):
        lens = Lens.objects.create(name="French New Wave", description="x")
        assert lens.slug == "french-new-wave"

    def test_collection_slug_minted_and_unique_within_lens(self):
        lens = LensFactory(slug="movements", name="Movements")
        c1 = Collection.objects.create(lens=lens, name="Noir", description="x")
        # a different name that slugifies to the same base collides -> suffixed
        c2 = Collection.objects.create(lens=lens, name="Noir!", description="x")
        assert c1.slug == "noir"
        assert c2.slug == "noir-2"

    def test_existing_slug_is_never_regenerated_on_rename(self):
        lens = LensFactory(slug="movements", name="Movements")
        c = Collection.objects.create(lens=lens, name="Noir", description="x")
        c.name = "Renamed Noir"
        c.save()
        c.refresh_from_db()
        assert c.slug == "noir"  # stable — it anchors #<slug> permalinks


@pytest.mark.django_db
class TestAdminHidesSlug:
    def test_lists_have_no_slug_column(self, staff_client):
        LensFactory(slug="movements", name="Movements")
        CollectionFactory(name="Noirs")
        lenses = staff_client.get(reverse("siteadmin:lenses_list")).content.decode()
        colls = staff_client.get(reverse("siteadmin:collections_list")).content.decode()
        assert "<th>Slug</th>" not in lenses
        assert "<th>Slug</th>" not in colls

    def test_collection_edit_form_has_no_slug_input(self, staff_client):
        col = CollectionFactory(name="Noirs")
        body = staff_client.get(
            reverse("siteadmin:collection_edit", args=[col.pk])
        ).content.decode()
        assert 'name="slug"' not in body  # no editable slug field
        assert 'name="name"' in body  # (sanity: the form still renders)

    def test_editing_a_collection_without_a_slug_field_keeps_its_slug(
        self, staff_client
    ):
        lens = LensFactory(slug="lists", name="Lists")
        col = CollectionFactory(lens=lens, name="Noirs")
        old_slug = col.slug
        resp = staff_client.post(
            reverse("siteadmin:collection_edit", args=[col.pk]),
            {
                "lens": lens.id,
                "name": "Noirs Redux",
                "description": "body",
                "short_description": "short",
            },
        )
        assert resp.status_code == 302  # saved + redirected
        col.refresh_from_db()
        assert col.name == "Noirs Redux"
        assert col.slug == old_slug  # unchanged despite the rename
