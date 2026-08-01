"""The siteadmin Analytics -> Visitors page: a live, read-only passthrough of
Umami sessions (nothing persisted). The network chokepoint (siteadmin.umami) is
mocked — the suite blocks real sockets."""

from unittest.mock import patch

import pytest
from django.urls import reverse


@pytest.mark.django_db
class TestVisitorsPage:
    def test_nav_has_analytics_visitors_entry(self, staff_client):
        body = staff_client.get(reverse("siteadmin:dashboard")).content.decode()
        assert 'href="/admin/analytics/visitors/"' in body
        assert ">Analytics<" in body  # the new sidebar group

    def test_page_renders_shell_when_configured(self, staff_client):
        with patch("siteadmin.umami.is_configured", return_value=True):
            body = staff_client.get(
                reverse("siteadmin:analytics_visitors")
            ).content.decode()
        assert 'data-range="72h"' in body  # range buttons present
        assert "data-rows" in body  # the async-filled table body

    def test_page_includes_the_workflow_path(self, staff_client):
        with patch("siteadmin.umami.is_configured", return_value=True):
            body = staff_client.get(
                reverse("siteadmin:analytics_visitors")
            ).content.decode()
        # the 4-stage funnel labels + sections (built client-side from session events)
        assert "Films Logged" in body
        assert "Questions Answered" in body
        assert "Recommendations Presented" in body
        assert "Sign Up Executed" in body
        assert "Other events" in body
        assert "Pages visited" in body

    def test_page_has_the_new_columns(self, staff_client):
        with patch("siteadmin.umami.is_configured", return_value=True):
            body = staff_client.get(
                reverse("siteadmin:analytics_visitors")
            ).content.decode()
        for col in (
            "Visitor",
            "First time?",
            "Last visit",
            "Device",
            "Location",
            "Converted?",
            "Events",
            "Pages",
            "Time spent",
        ):
            assert col in body, col

    def test_new_since_last_view_marker(self, staff_client):
        from ops.models import Setting

        with patch("siteadmin.umami.is_configured", return_value=True):
            b1 = staff_client.get(
                reverse("siteadmin:analytics_visitors")
            ).content.decode()
            # first-ever view: nothing to compare against + the mark gets stamped
            assert 'var LAST_VIEWED = "";' in b1
            assert Setting.objects.filter(key="visitors_last_viewed_at").exists()
            # next view carries the prior timestamp (so newer sessions flag as new)
            b2 = staff_client.get(
                reverse("siteadmin:analytics_visitors")
            ).content.decode()
            assert 'var LAST_VIEWED = "";' not in b2

    def test_page_shows_not_configured_state(self, staff_client):
        with patch("siteadmin.umami.is_configured", return_value=False):
            body = staff_client.get(
                reverse("siteadmin:analytics_visitors")
            ).content.decode()
        assert "isn't configured" in body

    def test_requires_staff(self, member_client, client):
        assert (
            member_client.get(reverse("siteadmin:analytics_visitors")).status_code
            == 302
        )
        assert client.get(reverse("siteadmin:analytics_visitors")).status_code == 302


@pytest.mark.django_db
class TestVisitorsData:
    URL = "analytics_visitors_data"

    def test_returns_sessions_newest_first_with_converted_flag(self, staff_client):
        rows = [
            {"id": "a", "lastAt": "2026-08-01T10:00:00Z", "views": 3, "events": 1},
            {"id": "b", "lastAt": "2026-08-01T09:00:00Z", "views": 1, "events": 0},
        ]
        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.list_sessions", return_value=(rows, False)) as m,
            patch("siteadmin.umami.converted_session_ids", return_value={"a"}),
        ):
            r = staff_client.get(reverse(f"siteadmin:{self.URL}") + "?range=week")
        assert r.status_code == 200
        j = r.json()
        assert j["ok"] is True and j["range"] == "week" and j["count"] == 2
        assert [s["id"] for s in j["sessions"]] == ["a", "b"]
        # the signed_up session is flagged converted; the other isn't
        assert j["sessions"][0]["converted"] is True
        assert j["sessions"][1]["converted"] is False
        m.assert_called_once_with("week")

    def test_converted_lookup_failure_degrades_to_no_conversions(self, staff_client):
        from siteadmin.umami import UmamiError

        rows = [{"id": "a", "lastAt": "2026-08-01T10:00:00Z", "views": 1, "events": 1}]
        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.list_sessions", return_value=(rows, False)),
            patch("siteadmin.umami.converted_session_ids", side_effect=UmamiError("x")),
        ):
            r = staff_client.get(reverse(f"siteadmin:{self.URL}"))
        assert r.status_code == 200  # the list still renders
        assert r.json()["sessions"][0]["converted"] is False

    def test_bad_range_falls_back_to_default(self, staff_client):
        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.list_sessions", return_value=([], False)) as m,
            patch("siteadmin.umami.converted_session_ids", return_value=set()),
        ):
            staff_client.get(reverse(f"siteadmin:{self.URL}") + "?range=bogus")
        m.assert_called_once_with("72h")  # coerced to DEFAULT_RANGE

    def test_not_configured_returns_error_payload(self, staff_client):
        with patch("siteadmin.umami.is_configured", return_value=False):
            r = staff_client.get(reverse(f"siteadmin:{self.URL}"))
        assert r.status_code == 200
        assert r.json() == {"ok": False, "error": "not_configured"}

    def test_api_error_degrades_gracefully(self, staff_client):
        from siteadmin.umami import UmamiError

        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch(
                "siteadmin.umami.list_sessions",
                side_effect=UmamiError("Umami API returned 403"),
            ),
        ):
            r = staff_client.get(reverse(f"siteadmin:{self.URL}"))
        assert r.status_code == 200  # never 500s the admin
        assert r.json()["ok"] is False
        assert "403" in r.json()["error"]

    def test_requires_staff(self, member_client):
        assert member_client.get(reverse(f"siteadmin:{self.URL}")).status_code == 302


SID = "4673dfd2-6cb3-5063-a53b-0a0ad9cc5e45"


@pytest.mark.django_db
class TestSessionActivity:
    def _url(self):
        return reverse("siteadmin:analytics_session_activity", args=[SID])

    def test_returns_pages_and_events(self, staff_client):
        payload = {
            "pages": ["/", "/canon/"],
            "events": ["signup_click"],
            "activity": [],
        }
        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.session_activity", return_value=payload) as m,
        ):
            r = staff_client.get(self._url() + "?range=week")
        assert r.status_code == 200
        j = r.json()
        assert j["ok"] is True
        assert j["pages"] == ["/", "/canon/"]
        assert j["events"] == ["signup_click"]
        m.assert_called_once_with(SID, "week")

    def test_not_configured(self, staff_client):
        with patch("siteadmin.umami.is_configured", return_value=False):
            r = staff_client.get(self._url())
        assert r.json() == {"ok": False, "error": "not_configured"}

    def test_requires_staff(self, member_client):
        assert member_client.get(self._url()).status_code == 302


@pytest.mark.django_db
class TestSessionActivityParsing:
    """siteadmin.umami.session_activity turns the raw (newest-first) activity feed
    into ordered, de-duped pages + the event names, mocking the network chokepoint."""

    def test_extracts_ordered_distinct_pages_and_events(self, settings):
        settings.UMAMI_WEBSITE_ID = "w"
        raw = [  # API returns newest-first; parser should re-order oldest-first
            {
                "createdAt": "2026-08-01T10:02:00Z",
                "eventType": 2,
                "eventName": "signup_click",
            },
            {"createdAt": "2026-08-01T10:01:30Z", "eventType": 1, "urlPath": "/canon/"},
            {"createdAt": "2026-08-01T10:01:00Z", "eventType": 1, "urlPath": "/"},
            {
                "createdAt": "2026-08-01T10:00:30Z",
                "eventType": 1,
                "urlPath": "/",
            },  # dup
        ]
        from siteadmin import umami

        with patch("siteadmin.umami._get", return_value=raw):
            out = umami.session_activity(SID, "72h")
        assert out["pages"] == ["/", "/canon/"]  # oldest-first, de-duped
        assert out["events"] == ["signup_click"]
