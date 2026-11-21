"""The site's own analytics on the page: no third-party tracker, the cbTrack
helper is always present, and the funnel events are wired into the pages."""

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse


@pytest.mark.django_db
class TestTrackerLoading:
    def test_no_third_party_tracker_and_the_helper_posts_to_our_endpoint(
        self, member_client
    ):
        body = member_client.get(reverse("canon")).content.decode()
        assert "umami" not in body.lower()
        assert "window.cbTrack" in body
        assert "'/a/e/'" in body
        assert "data-cb-event" in body


@pytest.mark.django_db
class TestFunnelEventsWired:
    def test_homepage_signup_and_pitch(self, client):
        body = client.get(
            "/welcome/"
        ).content.decode()  # marketing landing moved to /welcome
        assert 'data-signup="google"' in body and 'data-signup="apple"' in body
        assert "signup_click" in body and "pitch_opened" in body

    def test_canon_reached_3_goals(self, member, member_client):
        """The goals box moved to the member page's Canon tab when /canon/browse
        was retired; the funnel event rides with it."""
        body = member_client.get(f"/{member.profile_slug}/").content.decode()
        assert "reached_3_goals" in body

    def test_film_rated_in_guest_mode_script(self, client):
        # every guest rating emits film_rated (guest-mode module, site-wide for anon)
        assert "film_rated" in client.get(reverse("canon")).content.decode()

    def test_signed_up_armed_for_recent_signup(self, client):
        # a just-created account (date_joined ~ now) arms the conversion event
        u = get_user_model().objects.create_user(email="fresh2@x.test", password="x")
        client.force_login(u)
        body = client.get(reverse("canon")).content.decode()
        assert "setItem('cb_track_signed_up'" in body

    def test_signed_up_not_armed_for_old_account(self, client):
        # an account created outside the recent-signup window is not armed, but the
        # idle poller is always shipped
        import datetime

        from django.utils import timezone

        user_model = get_user_model()
        u = user_model.objects.create_user(email="old2@x.test", password="x")
        user_model.objects.filter(pk=u.pk).update(
            date_joined=timezone.now() - datetime.timedelta(days=3)
        )
        client.force_login(u)
        body = client.get(reverse("canon")).content.decode()
        assert "setItem('cb_track_signed_up'" not in body
        assert "window.cbTrack('signed_up')" in body

    def test_signup_signal_sets_session_flag(self, rf):
        from django.contrib.sessions.backends.db import SessionStore

        from accounts.signals import flag_new_signup

        req = rf.get("/")
        req.session = SessionStore()
        flag_new_signup(request=req, user=None)
        assert req.session.get("cb_signed_up") is True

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
