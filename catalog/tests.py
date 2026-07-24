import io
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from PIL import Image

from catalog.models import HeroImage
from catalog.views import HERO_MEDIA, HomeView

U = get_user_model()


def _png():
    """A tiny in-memory PNG for upload tests."""
    buf = io.BytesIO()
    Image.new("RGB", (120, 68), (40, 30, 20)).save(buf, "PNG")
    buf.seek(0)
    return SimpleUploadedFile("smoke.png", buf.read(), content_type="image/png")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp())
class HeroBannerTests(TestCase):
    """Admin-uploaded homepage banners join the built-in HERO_MEDIA rotation."""

    def setUp(self):
        self.staff = U.objects.create_user(email="s@example.com", password="x")
        self.staff.is_staff = True
        self.staff.is_active = True
        self.staff.save()

    def test_upload_enters_rotation_and_homepage_renders(self):
        c = Client()
        c.force_login(self.staff)
        r = c.post(
            "/admin/banners/new/",
            {
                "image": _png(),
                "credit": "Smoke · 2026",
                "alt": "smoke",
                "focus": "40% 40%",
                "source_url": "https://example.com/where-i-got-it",
                "is_active": "on",
            },
        )
        self.assertRedirects(r, "/admin/banners/")
        obj = HeroImage.objects.get(credit="Smoke · 2026")
        self.assertTrue(obj.image.storage.exists(obj.image.name))

        cands = HomeView()._hero_candidates()
        self.assertEqual(len(cands), len(HERO_MEDIA) + 1)  # built-ins + 1 uploaded
        self.assertTrue(any(x["url"] == obj.image.url for x in cands))

        # public homepage renders for an anonymous visitor
        self.assertEqual(Client().get("/").status_code, 200)
        # list page shows the uploaded banner
        self.assertContains(c.get("/admin/banners/"), "Smoke · 2026")

    def test_inactive_banner_excluded_from_rotation(self):
        HeroImage.objects.create(image=_png(), credit="Hidden", is_active=False)
        self.assertEqual(
            len(HomeView()._hero_candidates()), len(HERO_MEDIA)
        )  # built-ins only

    def test_credit_color_flows_to_hero_candidate(self):
        # the picked credit color reaches the render dict so the homepage can apply it
        HeroImage.objects.create(image=_png(), credit="X", credit_color="#123456")
        colors = [c.get("credit_color") for c in HomeView()._hero_candidates()]
        self.assertIn("#123456", colors)

    def test_source_url_is_required_on_upload(self):
        # provenance link is mandatory — an upload without it is rejected
        c = Client()
        c.force_login(self.staff)
        r = c.post(
            "/admin/banners/new/",
            {"image": _png(), "credit": "No source", "focus": "50% 50%"},
        )
        self.assertEqual(r.status_code, 200)  # re-renders the form, not a redirect
        self.assertFalse(HeroImage.objects.filter(credit="No source").exists())

    def test_banners_page_lists_pd_sources(self):
        # the reference modal of public-domain asset sources is available on the page
        c = Client()
        c.force_login(self.staff)
        body = c.get("/admin/banners/").content.decode()
        self.assertIn("pdSourcesModal", body)
        self.assertIn("publicdomainreview.org", body)

    def test_banner_console_requires_staff(self):
        member = U.objects.create_user(email="m@example.com", password="x")
        c = Client()
        c.force_login(member)
        # non-staff is redirected away from the console (per access rules)
        self.assertEqual(c.get("/admin/banners/").status_code, 302)
