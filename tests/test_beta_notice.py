"""The persistent 'early beta' notice UI was removed (its message is now folded
into the post-signup onboarding checklist toast, partials/_onboarding.html). The
dismiss endpoint + ``beta_notice_dismissed`` user flag are kept; these cover that
the endpoint still persists the flag on the user and requires login."""

import pytest
from django.urls import reverse


@pytest.mark.django_db
class TestBetaNoticeDismissEndpoint:
    def test_dismiss_endpoint_persists_on_user(self, member, member_client):
        r = member_client.post(reverse("beta_notice_dismiss"))
        assert r.status_code == 200 and r.json()["ok"] is True
        member.refresh_from_db()
        assert member.beta_notice_dismissed is True

    def test_dismiss_requires_login(self, client):
        assert client.post(reverse("beta_notice_dismiss")).status_code in (302, 403)
