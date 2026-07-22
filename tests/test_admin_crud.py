"""Admin-console write paths (the access matrix only covers GETs).

Exercises a representative Form CRUD round-trip — create / edit / delete a Lens —
plus the guards that matter: staff-only writes, PROTECT-blocked deletes, and
invalid forms re-rendering instead of saving.
"""

import pytest

from catalog.models import Lens
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
)

REDIRECT = (301, 302)


@pytest.mark.django_db
class TestLensAdminCRUD:
    def test_staff_creates_lens(self, staff_client):
        r = staff_client.post(
            "/admin/lenses/new/",
            {"name": "Movements X", "slug": "movements-x", "description": "d"},
        )
        assert r.status_code in REDIRECT
        assert Lens.objects.filter(slug="movements-x").exists()

    def test_staff_edits_lens(self, staff_client):
        lens = LensFactory(name="Old", slug="old-lens")
        r = staff_client.post(
            f"/admin/lenses/{lens.id}/",
            {"name": "New Name", "slug": "old-lens", "description": "d"},
        )
        assert r.status_code in REDIRECT
        lens.refresh_from_db()
        assert lens.name == "New Name"

    def test_staff_deletes_empty_lens(self, staff_client):
        lens = LensFactory(slug="temp-lens")
        r = staff_client.post(f"/admin/lenses/{lens.id}/delete/")
        assert r.status_code in REDIRECT
        assert not Lens.objects.filter(id=lens.id).exists()

    def test_delete_is_protected_when_lens_has_collections(self, staff_client):
        col = CollectionFactory()  # builds a lens + a collection under it
        lens = col.lens
        staff_client.post(f"/admin/lenses/{lens.id}/delete/")
        assert Lens.objects.filter(id=lens.id).exists()  # PROTECT blocked it

    def test_member_cannot_create_lens(self, member_client):
        r = member_client.post(
            "/admin/lenses/new/",
            {"name": "x", "slug": "x", "description": "d"},
        )
        assert r.status_code in REDIRECT  # staff_required bounces to /canon
        assert not Lens.objects.filter(slug="x").exists()

    def test_collection_edit_lists_and_links_member_films(self, staff_client):
        col = CollectionFactory()
        film = FilmFactory(title="Persona")
        CollectionFilmFactory(collection=col, film=film, justification="A masterwork.")
        r = staff_client.get(f"/admin/collections/{col.id}/")
        assert r.status_code == 200
        body = r.content.decode()
        assert "Persona" in body  # film listed
        assert film.tmdb_url in body  # linked out to its TMDB page
        assert "A masterwork." not in body  # justification intentionally not shown

    def test_invalid_form_rerenders_without_saving(self, staff_client):
        before = Lens.objects.count()  # migration-seeded lenses may be present
        r = staff_client.post(
            "/admin/lenses/new/",
            {"name": "", "slug": "", "description": ""},
        )
        assert r.status_code == 200  # re-rendered with errors, not redirected
        assert Lens.objects.count() == before  # nothing saved
