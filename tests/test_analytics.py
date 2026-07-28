"""Umami analytics: the tracker loads only when configured, the null-safe
cbTrack helper is always present, and the funnel events are wired into the pages."""

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse


@pytest.mark.django_db
class TestTrackerLoading:
    def test_off_by_default_but_helper_present(self, member_client):
        body = member_client.get(reverse("canon")).content.decode()
        assert "cloud.umami.is" not in body  # no tracker script when unconfigured
        assert "data-website-id" not in body
        assert "window.cbTrack" in body  # ...but the safe no-op helper always exists

    @override_settings(
        UMAMI_WEBSITE_ID="wid-123", UMAMI_SRC="https://umami.example/s.js"
    )
    def test_loads_when_configured(self, member_client):
        body = member_client.get(reverse("canon")).content.decode()
        assert 'data-website-id="wid-123"' in body
        assert "https://umami.example/s.js" in body


@pytest.mark.django_db
class TestFunnelEventsWired:
    def test_homepage_signup_and_pitch(self, client):
        body = client.get(
            "/welcome/"
        ).content.decode()  # marketing landing moved to /welcome
        assert 'data-signup="google"' in body and 'data-signup="apple"' in body
        assert "signup_click" in body and "pitch_opened" in body

    def test_logger_reached_10_films(self, member_client):
        body = member_client.get(reverse("logger")).content.decode()
        assert "reached_10_films" in body
        assert "same_session" in body  # the "before leaving the logger" flag

    def test_canon_reached_3_goals(self, member_client):
        body = member_client.get(reverse("canon")).content.decode()
        assert "reached_3_goals" in body

    def test_own_profile_fires_reached_profile(self, member, member_client):
        body = member_client.get(
            reverse("profile", args=[member.profile_slug])
        ).content.decode()
        assert "reached_profile" in body

    def test_other_users_profile_does_not_fire_reached_profile(
        self, member, member_client
    ):
        other = get_user_model().objects.create_user(email="other@x.test", password="x")
        body = member_client.get(
            reverse("profile", args=[other.profile_slug])
        ).content.decode()
        assert "reached_profile" not in body  # only fires on your OWN profile
