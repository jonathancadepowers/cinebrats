from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from ops.models import Faq

U = get_user_model()


class GuideAdminTests(TestCase):
    """Staff CRUD over the public /guide FAQ entries."""

    def setUp(self):
        self.staff = U.objects.create_user(email="s@example.com", password="x")
        self.staff.is_staff = True
        self.staff.is_active = True
        self.staff.save()
        self.c = Client()
        self.c.force_login(self.staff)

    def test_list_create_edit_delete(self):
        # list
        self.assertEqual(self.c.get("/admin/guide/").status_code, 200)
        # create
        r = self.c.post(
            "/admin/guide/new/",
            {
                "question": "What is a test?",
                "order": 5,
                "answer": "A **test** answer.",
            },
        )
        self.assertRedirects(r, "/admin/guide/")
        faq = Faq.objects.get(question="What is a test?")
        self.assertEqual(faq.order, 5)
        # edit
        r = self.c.post(
            f"/admin/guide/{faq.pk}/",
            {
                "question": "What is a test?",
                "order": 2,
                "answer": "Edited answer.",
            },
        )
        self.assertRedirects(r, "/admin/guide/")
        faq.refresh_from_db()
        self.assertEqual(faq.order, 2)
        self.assertEqual(faq.answer, "Edited answer.")
        # delete
        r = self.c.post(f"/admin/guide/{faq.pk}/delete/")
        self.assertRedirects(r, "/admin/guide/")
        self.assertFalse(Faq.objects.filter(pk=faq.pk).exists())

    def test_guide_requires_staff(self):
        member = U.objects.create_user(email="m@example.com", password="x")
        c = Client()
        c.force_login(member)
        self.assertEqual(c.get("/admin/guide/").status_code, 302)  # redirected away


class GuideHiddenTests(TestCase):
    """A Q/A marked hidden stays in the DB/admin but drops off public /guide."""

    def test_hidden_faq_excluded_from_public_guide(self):
        Faq.objects.create(question="Visible question", answer="A", order=1)
        Faq.objects.create(question="Secret question", answer="A", order=2, hidden=True)
        body = Client().get("/guide/").content.decode()  # /guide is public
        assert "Visible question" in body
        assert "Secret question" not in body

    def test_admin_can_toggle_hidden(self):
        staff = U.objects.create_user(email="h@example.com", password="x")
        staff.is_staff = True
        staff.is_active = True
        staff.save()
        c = Client()
        c.force_login(staff)
        faq = Faq.objects.create(question="Toggle me", answer="A", order=1)
        # check the box → hidden
        c.post(
            f"/admin/guide/{faq.pk}/",
            {"question": "Toggle me", "order": 1, "answer": "A", "hidden": "on"},
        )
        faq.refresh_from_db()
        assert faq.hidden is True
        # omit the box → visible again
        c.post(
            f"/admin/guide/{faq.pk}/",
            {"question": "Toggle me", "order": 1, "answer": "A"},
        )
        faq.refresh_from_db()
        assert faq.hidden is False
