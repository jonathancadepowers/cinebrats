"""Phone signups get a one-time Welcome modal on /logger instead of the toast
onboarding; Get Started clears it and finishes onboarding for good."""

import pytest
from django.urls import reverse

from accounts.adapters import _is_mobile
from tests.factories import UserFactory


class _Req:
    def __init__(self, ua):
        self.META = {"HTTP_USER_AGENT": ua}


def test_is_mobile_detects_phones_not_desktop():
    assert _is_mobile(_Req("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Mobile/15E148"))
    assert _is_mobile(_Req("Mozilla/5.0 (Linux; Android 14) Mobile Safari"))
    assert not _is_mobile(
        _Req("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/120")
    )
    assert not _is_mobile(_Req(""))


@pytest.mark.django_db
class TestMobileWelcome:
    def test_modal_shows_on_logger_when_pending(self, client):
        u = UserFactory(mobile_welcome_pending=True)
        client.force_login(u)
        body = client.get("/logger/").content.decode()
        assert "Welcome to CineBrats" in body
        assert "data-welcome" in body

    def test_no_modal_when_not_pending(self, client):
        u = UserFactory(mobile_welcome_pending=False)
        client.force_login(u)
        body = client.get("/logger/").content.decode()
        assert "data-welcome" not in body

    def test_toasts_suppressed_while_pending(self, client):
        # `cb-onb-toast__dot` renders only in the toast markup (unlike
        # `data-onb-toast`, which also appears in the logger's JS selectors).
        # Positive control: a non-pending state-1 user DOES get the toast.
        shown = UserFactory(mobile_welcome_pending=False, onboarding_state=1)
        client.force_login(shown)
        assert "cb-onb-toast__dot" in client.get("/logger/").content.decode()
        # Pending → the toast is suppressed.
        pending = UserFactory(mobile_welcome_pending=True, onboarding_state=1)
        client.force_login(pending)
        assert "cb-onb-toast__dot" not in client.get("/logger/").content.decode()

    def test_get_started_ack_clears_flag_and_finishes(self, client):
        u = UserFactory(mobile_welcome_pending=True, onboarding_state=1)
        client.force_login(u)
        r = client.post(reverse("mobile_welcome_ack"), HTTP_X_REQUESTED_WITH="fetch")
        assert r.status_code == 200
        u.refresh_from_db()
        assert u.mobile_welcome_pending is False
        assert u.onboarding_state == 5  # terminal — no toasts ever again
