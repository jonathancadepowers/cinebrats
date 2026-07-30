"""Access-control rules (LoginRequiredMiddleware + staff gate on /admin).

* Homepage and any user's public profile: open to everyone.
* Every other page: login required (anonymous → redirected to the homepage).
* /admin: staff only (signed-in non-staff → redirected to /canon, no error).
"""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

LOCMEM = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "access-tests",
    }
}


@override_settings(CACHES=LOCMEM)
class AccessControlTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.member = User.objects.create_user(email="member@x.com", password="x")
        self.other = User.objects.create_user(email="other@x.com", password="x")
        self.staff = User.objects.create_user(
            email="staff@x.com", password="x", is_staff=True
        )

    # --- anonymous ----------------------------------------------------------
    def test_anon_homepage_ok(self):
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_anon_any_profile_ok(self):
        # another user's profile is public, like the homepage
        self.assertEqual(
            self.client.get(f"/{self.member.profile_slug}/").status_code, 200
        )

    def test_anon_protected_pages_redirect_home(self):
        # NB: /guide/ is intentionally public (it carries the privacy/terms/legal
        # notices, which must be reachable without an account) — see the access
        # matrix in tests/test_access_matrix.py.
        # NB: /canon/ and /logger/ are now PUBLIC (the Logger is the front door) —
        # covered by the anon 200 tests, not here.
        for path in ("/settings/", "/home/"):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 302, path)
            self.assertEqual(r.headers["Location"], "/", path)

    def test_anon_admin_redirects_home(self):
        r = self.client.get("/admin/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["Location"], "/")

    # --- signed-in non-staff member ----------------------------------------
    def test_member_can_reach_own_areas(self):
        self.client.force_login(self.member)
        for path in (
            "/canon/",
            "/logger/",
            "/settings/",
            f"/{self.member.profile_slug}/",
        ):
            self.assertEqual(self.client.get(path).status_code, 200, path)

    def test_member_can_view_other_profile(self):
        self.client.force_login(self.member)
        self.assertEqual(
            self.client.get(f"/{self.other.profile_slug}/").status_code, 200
        )

    def test_member_admin_redirects_to_canon(self):
        self.client.force_login(self.member)
        r = self.client.get("/admin/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["Location"], "/canon/")

    # --- staff --------------------------------------------------------------
    def test_staff_can_reach_admin(self):
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get("/admin/").status_code, 200)

    def test_admin_link_in_avatar_dropdown_for_staff(self):
        self.client.force_login(self.staff)
        html = self.client.get("/settings/").content.decode()
        self.assertIn('href="/admin/"', html)

    def test_no_admin_link_in_avatar_dropdown_for_members(self):
        self.client.force_login(self.member)
        html = self.client.get("/settings/").content.decode()
        self.assertNotIn('href="/admin/"', html)


@override_settings(CACHES=LOCMEM)
class ProfileCompletedByLensTests(TestCase):
    """Completed collections on the profile are grouped by Lens, in the canonical
    order (Lists → Movements → Auteurs), each group rendered under a lens header."""

    def test_completed_collections_grouped_by_lens(self):
        from decimal import Decimal

        from tests.factories import (
            CollectionFactory,
            CollectionFilmFactory,
            FilmFactory,
            LensFactory,
            UserFactory,
            UserFilmFactory,
        )

        user = UserFactory()
        # deliberately create out of canonical order to prove the view re-sorts
        auteurs = LensFactory(slug="auteurs", name="Auteurs")
        lists = LensFactory(slug="lists", name="Lists")
        movements = LensFactory(slug="movements", name="Movements")
        cols = {
            "Auteurs": CollectionFactory(lens=auteurs, name="Kubrick"),
            "Lists": CollectionFactory(lens=lists, name="Greatest Films"),
            "Movements": CollectionFactory(lens=movements, name="French New Wave"),
        }
        for col in cols.values():
            for _ in range(2):  # every film in the collection is seen → completed
                f = FilmFactory()
                CollectionFilmFactory(collection=col, film=f)
                UserFilmFactory(user=user, film=f, rating=Decimal("0.80"))

        self.client.force_login(user)
        r = self.client.get(f"/{user.profile_slug}/")
        self.assertEqual(r.status_code, 200)

        groups = r.context["completed_by_lens"]
        # canonical lens order, regardless of creation order
        self.assertEqual([g["lens"] for g in groups], ["Lists", "Movements", "Auteurs"])
        by_lens = {g["lens"]: [c["name"] for c in g["collections"]] for g in groups}
        self.assertEqual(by_lens["Lists"], ["Greatest Films"])
        self.assertEqual(by_lens["Movements"], ["French New Wave"])
        self.assertEqual(by_lens["Auteurs"], ["Kubrick"])
        # the lens sub-headers render in the page
        self.assertIn('class="donegroup__lens"', r.content.decode())
