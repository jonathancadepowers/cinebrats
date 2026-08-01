"""Umami analytics: the tracker loads only when configured, the null-safe
cbTrack helper is always present, and the funnel events are wired into the pages."""

import pytest
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse


@pytest.mark.django_db
class TestTrackerLoading:
    # Pin the id blank so the assertion holds regardless of a local .env that may
    # set UMAMI_WEBSITE_ID (dotenv is loaded into settings at import).
    @override_settings(UMAMI_WEBSITE_ID="")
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

    def test_logger_reached_10_films(self, client):
        # The logger's 10-film milestone is now the guest pairing onboarding, so
        # the funnel event lives in the anon-only block (fired when a guest crosses
        # 10 rated films — the moment the recommendations unlock).
        body = client.get(reverse("logger")).content.decode()
        assert "reached_10_films" in body
        assert "same_session" in body  # the "before leaving the logger" flag

    def test_canon_reached_3_goals(self, member_client):
        body = member_client.get(reverse("canon")).content.decode()
        assert "reached_3_goals" in body

    def test_logger_visitor_flow_events_wired(self, client):
        # the per-session "Visitors" checklist events, all in the anon logger JS
        body = client.get("/logger/").content.decode()
        for ev in (
            "film_rated",  # (also in guest-mode script)
            "logger_filter",
            "pairing_answered",
            "pairing_submit",
            "pairing_more_films",
            "pairing_results",
            "signup_google",
            "signup_apple",
        ):
            assert ev in body, ev
        # per-question tracking (event names built as 'q_' + question → feeds the
        # "Questions Answered" count); assert the wiring since names are dynamic
        for q in ("foreign", "decade", "focus"):
            assert f"fireQ('{q}')" in body, q

    def test_film_rated_in_guest_mode_script(self, client):
        # every guest rating emits film_rated (guest-mode module, on /canon too)
        assert "film_rated" in client.get("/canon/").content.decode()

    def test_signed_up_arms_once_after_signup(self, member, member_client):
        # the user_signed_up signal sets a session flag; the first authed render
        # arms a localStorage flag (survives the paired-signup reload), then it's
        # popped so the next render doesn't re-arm.
        session = member_client.session
        session["cb_signed_up"] = True
        session.save()
        first = member_client.get(reverse("canon")).content.decode()
        assert "localStorage.setItem('cb_track_signed_up','1')" in first
        second = member_client.get(reverse("canon")).content.decode()
        assert (
            "localStorage.setItem('cb_track_signed_up','1')" not in second
        )  # one-shot

    def test_signed_up_not_armed_without_flag(self, member_client):
        # the firing poller is always present, but it only fires when the flag was armed
        body = member_client.get(reverse("canon")).content.decode()
        assert "localStorage.setItem('cb_track_signed_up','1')" not in body
        assert "umami.track('signed_up')" in body  # the (idle) poller is always shipped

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
