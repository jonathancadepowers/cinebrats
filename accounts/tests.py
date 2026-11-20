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
        # (/home/ was a signed-in page with no content; the route is gone.)
        for path in ("/settings/", "/logger/"):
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
    """A member page's Canon section is browsed by Lens: three picker boxes, each
    opening its own table of that Lens's collections.

    Order is Movements → Auteurs → Lists, matching how /canon presents the three
    Lenses. (The retired profile page used its own Lists-first order; the page
    that replaced it follows the canon's.)"""

    def test_collections_are_split_into_one_table_per_lens(self):
        from decimal import Decimal

        from scoring.scoring import bump_canon_version
        from tests.factories import (
            CollectionFactory,
            CollectionFilmFactory,
            FilmFactory,
            LensFactory,
            UserFactory,
            UserFilmFactory,
        )

        user = UserFactory()
        # deliberately create out of display order to prove the view re-sorts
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
                # poster_path, because the Progress-track fill art can only
                # use a film that actually has a poster.
                f = FilmFactory(poster_path="/poster.jpg")
                CollectionFilmFactory(collection=col, film=f)
                UserFilmFactory(user=user, film=f, rating=Decimal("0.80"))

        # The factories write collection_films directly rather than through
        # scoring.mutations, so the cached canon index would still hold whatever
        # an earlier test in this module left behind. Bump it as a real write
        # would, or this passes alone and fails in the suite.
        bump_canon_version()

        self.client.force_login(user)
        r = self.client.get(f"/{user.profile_slug}/")
        self.assertEqual(r.status_code, 200)

        # The member page's Canon section is browsed by Lens: one box per Lens,
        # each opening its own table of that Lens's collections.
        lenses = r.context["canon"]["lenses"]
        self.assertEqual([x["slug"] for x in lenses], ["movements", "auteurs", "lists"])
        by_lens = {x["label"]: [row["name"] for row in x["rows"]] for x in lenses}
        self.assertEqual(by_lens["Lists"], ["Greatest Films"])
        self.assertEqual(by_lens["Movements"], ["French New Wave"])
        self.assertEqual(by_lens["Auteurs"], ["Kubrick"])
        # every collection is complete, so each Lens reads 100%
        self.assertEqual([x["pct"] for x in lenses], [100, 100, 100])
        # the three picker boxes render in the page
        html = r.content.decode()
        for slug in ("movements", "auteurs", "lists"):
            self.assertIn(f'data-lensbox="{slug}"', html)
            self.assertIn(f'data-lenspanel="{slug}"', html)
        # Movements is picked on load and its panel shows; the others wait.
        self.assertIn('class="lensbox is-on" data-lensbox="movements"', html)
        self.assertIn('aria-labelledby="lenstab-movements">', html)
        for slug in ("auteurs", "lists"):
            self.assertIn(f'class="lensbox" data-lensbox="{slug}"', html)
            self.assertIn(f'aria-labelledby="lenstab-{slug}" hidden', html)
        # the Badge column is gone from this table — badges live on their own tab
        self.assertNotIn("crow__badge", html)
        # Goals is the fourth door in the same row, and the goals table moved
        # inside its panel rather than standing in a box of its own above.
        self.assertIn('data-lensbox="goals"', html)
        self.assertIn('aria-labelledby="lenstab-goals" hidden', html)
        self.assertIn("gtab", html)
        self.assertNotIn("goals__bar", html)
        # The track beside a Progress strip carries no payload at all any
        # more: it used to hold a run of the collection's posters, and is now
        # a halftone dissolve drawn in CSS. A row ships its marks and nothing
        # else, in every Lens.
        by_slug = {x["slug"]: x for x in lenses}
        for slug in ("movements", "auteurs", "lists"):
            self.assertTrue(by_slug[slug]["rows"], f"no {slug} row to check")
            for row in by_slug[slug]["rows"]:
                self.assertNotIn("posters", row, f"{row['name']} still ships art")
                self.assertNotIn("art_align", row, f"{row['name']} still ships art")
                # One mark per film, each naming the film it stands for —
                # every mark on the page is the same size, so a collection
                # with more films than the track holds ships a sample of 43
                # rather than a smaller mark.
                self.assertEqual(len(row["ticks"]), min(row["size"], 43))
                ids = [t["film_id"] for t in row["ticks"]]
                self.assertEqual(len(ids), len(set(ids)), f"{row['name']} repeats")
                for t in row["ticks"]:
                    self.assertTrue(t["film_id"])
                    self.assertTrue(t["tip"])
        self.assertIn("crow__dissolve", html)
        self.assertNotIn("crow__art", html)
        # The panel carries neither a "CANON PROGRESS" header chip nor an info
        # mark — the proportional rule is the first thing in the box and says
        # what it is on its own. (Other boxes keep both; this is panel-scoped.)
        canon_box = html.split('data-panel="canon"', 1)[1].split("hp-panel", 1)[0]
        self.assertNotIn("favbox__head", canon_box)
        self.assertNotIn("box-info", canon_box)
        self.assertIn("canon__rule", canon_box)


# Its own cache location. The canon index is cached under the CanonVersion,
# and a TestCase rolls the DB back but not the cache — so sharing a location
# with the class above means inheriting whatever index it left behind under
# the version number this class is about to mint again.
@override_settings(
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "tick-sample-tests",
        }
    }
)
class CanonTickSampleTests(TestCase):
    """Every mark on the Canon table is the same size, so a collection with
    more films than the track holds ships a SAMPLE of them — not a strip of
    smaller marks, and not the first N in date order, which would make every
    long row a strip about the oldest films in it."""

    def setUp(self):
        # Between methods too: the version this test mints is the version the
        # last one minted, so without this the second test reads the first
        # test's canon out of the cache.
        from django.core.cache import cache

        cache.clear()

    def _rows(self, user):
        from scoring.scoring import bump_canon_version

        bump_canon_version()
        self.client.force_login(user)
        r = self.client.get(f"/{user.profile_slug}/")
        self.assertEqual(r.status_code, 200)
        lenses = {x["slug"]: x for x in r.context["canon"]["lenses"]}
        rows = lenses["lists"]["rows"]
        self.assertTrue(rows, "the Lists lens shipped no rows")
        return rows

    def test_a_long_collection_ships_a_stable_sample_of_its_films(self):
        from tests.factories import (
            CollectionFactory,
            CollectionFilmFactory,
            FilmFactory,
            LensFactory,
            UserFactory,
        )

        user = UserFactory()
        col = CollectionFactory(
            lens=LensFactory(slug="lists", name="Lists"), name="Big"
        )
        members = set()
        for _ in range(50):
            f = FilmFactory()
            CollectionFilmFactory(collection=col, film=f)
            members.add(f.id)

        row = self._rows(user)[0]
        ids = [t["film_id"] for t in row["ticks"]]
        # The true size still prints beside the strip; only the marks are cut.
        self.assertEqual(row["size"], 50)
        self.assertEqual(len(ids), 43)
        self.assertEqual(len(ids), len(set(ids)), "a film got two marks")
        self.assertTrue(set(ids) <= members, "a mark for a film not in the set")
        # Seeded on the collection, so the strip holds still between loads —
        # marks that reshuffled would make the row look like it had changed.
        self.assertEqual(ids, [t["film_id"] for t in self._rows(user)[0]["ticks"]])

    def test_a_short_collection_keeps_every_film(self):
        from tests.factories import (
            CollectionFactory,
            CollectionFilmFactory,
            FilmFactory,
            LensFactory,
            UserFactory,
        )

        user = UserFactory()
        col = CollectionFactory(lens=LensFactory(slug="lists", name="Lists"), name="Sm")
        for _ in range(6):
            CollectionFilmFactory(collection=col, film=FilmFactory())

        row = self._rows(user)[0]
        self.assertEqual(len(row["ticks"]), 6)
