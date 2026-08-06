"""A failed social sign-in (user returned to our OAuth callback but the cycle
errored) is surfaced to admins via ops.InfraNotification, so a later
"clicked Google — didn't finish" can be told apart: a real technical error vs.
the user declining at the provider."""

import pytest
from allauth.socialaccount.providers.base.constants import AuthError
from django.test import RequestFactory

from accounts.adapters import SocialAccountAdapter
from ops.models import InfraNotification


def _provider(pid="google"):
    return type("P", (), {"id": pid})()


@pytest.mark.django_db
class TestOAuthErrorNotify:
    def _call(self, *, error, exception=None):
        adapter = SocialAccountAdapter()
        req = RequestFactory().get("/accounts/google/login/callback/")
        adapter.on_authentication_error(
            req, _provider("google"), error=error, exception=exception
        )

    def test_technical_error_pushes_a_warning(self):
        self._call(
            error=AuthError.UNKNOWN, exception=ValueError("token exchange failed")
        )
        n = InfraNotification.objects.get()
        assert n.level == InfraNotification.Level.WARNING
        assert n.source == "oauth"
        assert "google" in n.title
        assert "ValueError" in n.message  # the exception type is captured

    def test_user_decline_is_info_not_warning(self):
        self._call(error=AuthError.DENIED)
        n = InfraNotification.objects.get()
        assert n.level == InfraNotification.Level.INFO
        assert "declined" in n.title.lower()

    def test_cancelled_is_info(self):
        self._call(error=AuthError.CANCELLED)
        assert InfraNotification.objects.get().level == InfraNotification.Level.INFO

    def test_hook_never_raises_and_returns(self):
        # Best-effort: even with a bare string provider (no .id) it must not raise.
        adapter = SocialAccountAdapter()
        req = RequestFactory().get("/x/")
        # should complete without error even if notification bookkeeping hiccups
        adapter.on_authentication_error(req, "google", error=AuthError.UNKNOWN)
        assert InfraNotification.objects.count() >= 1
