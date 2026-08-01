"""The siteadmin Cookies page — a per-device analytics opt-out. A staff button
sets/clears the first-party `cb_notrack` cookie; when present, the Umami tracker
is not emitted (templates/partials/_analytics.html)."""

import pytest
from django.test import override_settings
from django.urls import reverse

from siteadmin.views import NOTRACK_COOKIE


@pytest.mark.django_db
class TestCookiesAdmin:
    def test_nav_has_cookies_entry(self, staff_client):
        body = staff_client.get(reverse("siteadmin:dashboard")).content.decode()
        assert 'href="/admin/cookies/"' in body

    def test_page_shows_tracked_state_by_default(self, staff_client):
        body = staff_client.get(reverse("siteadmin:cookies")).content.decode()
        assert "Tracked" in body
        assert "Exclude this device" in body

    def test_exclude_sets_cookie(self, staff_client):
        r = staff_client.post(reverse("siteadmin:cookies_exclude"))
        assert r.status_code == 302
        assert r.cookies[NOTRACK_COOKIE].value == "1"
        # durable + safe: long-lived, HttpOnly, Lax
        assert int(r.cookies[NOTRACK_COOKIE]["max-age"]) > 0
        assert r.cookies[NOTRACK_COOKIE]["httponly"]
        assert r.cookies[NOTRACK_COOKIE]["samesite"].lower() == "lax"

    def test_page_reflects_excluded_state_when_cookie_present(self, staff_client):
        staff_client.cookies[NOTRACK_COOKIE] = "1"
        body = staff_client.get(reverse("siteadmin:cookies")).content.decode()
        assert "Excluded" in body
        assert "Re-enable tracking" in body

    def test_enable_clears_cookie(self, staff_client):
        staff_client.cookies[NOTRACK_COOKIE] = "1"
        r = staff_client.post(reverse("siteadmin:cookies_enable"))
        assert r.status_code == 302
        # a delete is a cookie with an expiry in the past / max-age 0
        assert r.cookies[NOTRACK_COOKIE]["max-age"] == 0

    def test_get_only_endpoints_reject_get(self, staff_client):
        # they mutate state → POST-only
        assert staff_client.get(reverse("siteadmin:cookies_exclude")).status_code == 405
        assert staff_client.get(reverse("siteadmin:cookies_enable")).status_code == 405

    def test_requires_staff(self, member_client, client):
        # non-staff is redirected to /canon; anon to /
        assert member_client.get(reverse("siteadmin:cookies")).status_code == 302
        assert client.get(reverse("siteadmin:cookies")).status_code == 302


@pytest.mark.django_db
class TestTrackerSuppression:
    @override_settings(
        UMAMI_WEBSITE_ID="wid-abc", UMAMI_SRC="https://umami.example/s.js"
    )
    def test_tracker_loads_without_the_optout_cookie(self, member_client):
        body = member_client.get(reverse("canon")).content.decode()
        assert "https://umami.example/s.js" in body  # tracker present

    @override_settings(
        UMAMI_WEBSITE_ID="wid-abc", UMAMI_SRC="https://umami.example/s.js"
    )
    def test_optout_cookie_suppresses_the_tracker(self, member_client):
        member_client.cookies[NOTRACK_COOKIE] = "1"
        body = member_client.get(reverse("canon")).content.decode()
        assert "https://umami.example/s.js" not in body  # suppressed on this device
        assert "window.cbTrack" in body  # ...but the null-safe helper still exists
