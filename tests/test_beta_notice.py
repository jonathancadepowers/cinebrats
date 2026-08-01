"""The persistent 'early beta' notice: shown only to signed-in users who haven't
dismissed it; dismissal is stored on the user record (sticks across devices)."""

import pytest
from django.core.cache import cache
from django.urls import reverse


@pytest.mark.django_db
class TestBetaNotice:
    def test_shown_to_authed_not_dismissed(self, member_client):
        body = member_client.get(reverse("canon")).content.decode()
        assert "data-beta-notice" in body
        assert "free and in early beta" in body

    def test_hidden_when_dismissed(self, member, member_client):
        member.beta_notice_dismissed = True
        member.save(update_fields=["beta_notice_dismissed"])
        body = member_client.get(reverse("canon")).content.decode()
        assert "data-beta-notice" not in body

    def test_hidden_for_anonymous(self, client):
        # /canon is public, but the notice is for logged-in users only
        body = client.get(reverse("canon")).content.decode()
        assert "data-beta-notice" not in body

    def test_dismiss_endpoint_persists_on_user(self, member, member_client):
        r = member_client.post(reverse("beta_notice_dismiss"))
        assert r.status_code == 200 and r.json()["ok"] is True
        member.refresh_from_db()
        assert member.beta_notice_dismissed is True

    def test_dismiss_requires_login(self, client):
        assert client.post(reverse("beta_notice_dismiss")).status_code in (302, 403)

    def test_more_info_links_to_new_features_faq(self, member_client):
        from ops.models import Faq

        Faq.objects.create(
            question="What new features does CineBrats plan to add?",
            answer="Soon.",
            order=99,
        )
        cache.delete("cb_beta_faq_slug")  # recompute now that the FAQ exists
        body = member_client.get(reverse("canon")).content.decode()
        assert "/guide/#what-new-features-does-cinebrats-plan-to-add" in body
