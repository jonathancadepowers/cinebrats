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
        # the Sign Up card distinguishes a clicked-but-abandoned sign-in from a
        # never-clicked one (a signup_google/apple click without signed_up)
        assert "didn’t finish" in body
        assert "wf-step--partial" in body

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

    def test_returns_sessions_with_converted_and_duration(self, staff_client):
        rows = [
            {"id": "a", "lastAt": "2026-08-01T10:00:00Z", "views": 3, "events": 1},
            {"id": "b", "lastAt": "2026-08-01T09:00:00Z", "views": 1, "events": 0},
        ]
        metrics = {
            "a": {"converted": True, "last_visit_seconds": 42, "entry_path": "/"},
            "b": {"converted": False, "last_visit_seconds": 0, "entry_path": "/"},
        }
        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.list_sessions", return_value=(rows, False)) as m,
            patch("siteadmin.umami.session_metrics", return_value=metrics),
        ):
            r = staff_client.get(reverse(f"siteadmin:{self.URL}") + "?range=week")
        assert r.status_code == 200
        j = r.json()
        assert j["ok"] is True and j["range"] == "week" and j["count"] == 2
        assert [s["id"] for s in j["sessions"]] == ["a", "b"]
        assert j["sessions"][0]["converted"] is True
        assert j["sessions"][0]["last_visit_seconds"] == 42
        assert j["sessions"][1]["converted"] is False
        m.assert_called_once_with("week")

    def test_member_only_sessions_are_filtered_out(self, staff_client):
        rows = [
            {"id": "guest", "lastAt": "2026-08-01T10:00:00Z", "views": 1, "events": 1},
            {"id": "member", "lastAt": "2026-08-01T09:00:00Z", "views": 1, "events": 1},
        ]
        metrics = {
            "guest": {"member_only": False, "entry_path": "/"},
            "member": {"member_only": True, "entry_path": "/"},
        }
        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.list_sessions", return_value=(rows, False)),
            patch("siteadmin.umami.session_metrics", return_value=metrics),
        ):
            j = staff_client.get(reverse(f"siteadmin:{self.URL}")).json()
        ids = [s["id"] for s in j["sessions"]]
        assert ids == ["guest"]  # the pure-member session is dropped
        assert j["count"] == 1

    def test_non_homepage_entry_sessions_are_filtered_out(self, staff_client):
        rows = [
            {"id": "home", "lastAt": "2026-08-01T10:00:00Z", "views": 1, "events": 1},
            {"id": "guide", "lastAt": "2026-08-01T09:00:00Z", "views": 1, "events": 1},
        ]
        metrics = {
            "home": {"member_only": False, "entry_path": "/"},
            "guide": {"member_only": False, "entry_path": "/guide/"},
        }
        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.list_sessions", return_value=(rows, False)),
            patch("siteadmin.umami.session_metrics", return_value=metrics),
        ):
            j = staff_client.get(reverse(f"siteadmin:{self.URL}")).json()
        assert [s["id"] for s in j["sessions"]] == ["home"]  # only homepage entries

    def test_metrics_failure_degrades_gracefully(self, staff_client):
        from siteadmin.umami import UmamiError

        rows = [{"id": "a", "lastAt": "2026-08-01T10:00:00Z", "views": 1, "events": 1}]
        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.list_sessions", return_value=(rows, False)),
            patch("siteadmin.umami.session_metrics", side_effect=UmamiError("x")),
        ):
            r = staff_client.get(reverse(f"siteadmin:{self.URL}"))
        assert r.status_code == 200  # the list still renders
        s = r.json()["sessions"][0]
        assert s["converted"] is False and s["last_visit_seconds"] is None

    def test_new_flag_uses_last_view_high_water_mark(self, staff_client):
        # first fetch sets the mark to the newest activity shown → nothing is "new"
        rows1 = [{"id": "a", "lastAt": "2026-08-01T10:00:00Z", "views": 1, "events": 0}]
        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.list_sessions", return_value=(rows1, False)),
            patch("siteadmin.umami.session_metrics", return_value={}),
        ):
            j1 = staff_client.get(reverse(f"siteadmin:{self.URL}")).json()
        assert j1["sessions"][0]["is_new"] is False  # first-ever view baselines
        # a newer session appears → flagged new; the already-seen one is not
        rows2 = [
            {"id": "b", "lastAt": "2026-08-01T12:00:00Z", "views": 1, "events": 0},
            {"id": "a", "lastAt": "2026-08-01T10:00:00Z", "views": 1, "events": 0},
        ]
        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.list_sessions", return_value=(rows2, False)),
            patch("siteadmin.umami.session_metrics", return_value={}),
        ):
            j2 = staff_client.get(reverse(f"siteadmin:{self.URL}")).json()
        by_id = {s["id"]: s for s in j2["sessions"]}
        assert by_id["b"]["is_new"] is True
        assert by_id["a"]["is_new"] is False

    def test_bad_range_falls_back_to_default(self, staff_client):
        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.list_sessions", return_value=([], False)) as m,
            patch("siteadmin.umami.session_metrics", return_value={}),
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
            {
                "createdAt": "2026-08-01T10:01:30Z",
                "eventType": 1,
                "urlPath": "/canon/",
                "referrerDomain": "t.co",
            },
            {
                "createdAt": "2026-08-01T10:01:00Z",
                "eventType": 1,
                "urlPath": "/",
                "referrerDomain": "google.com",
            },
            {
                "createdAt": "2026-08-01T10:00:30Z",
                "eventType": 1,
                "urlPath": "/",
                "referrerDomain": "google.com",
            },  # dup page + dup referrer
        ]
        from siteadmin import umami

        with patch("siteadmin.umami._get", return_value=raw):
            out = umami.session_activity(SID, "72h")
        assert out["pages"] == ["/", "/canon/"]  # oldest-first, de-duped
        assert out["events"] == ["signup_click"]
        assert out["referrers"] == ["google.com", "t.co"]  # first-seen order, de-duped


@pytest.mark.django_db
class TestSessionMetricsParsing:
    """session_metrics computes, per session, the MOST RECENT visit's duration
    (stopping at sign-up) + a converted flag, from the raw events stream."""

    def test_latest_visit_duration_and_signup_cap(self, settings):
        settings.UMAMI_WEBSITE_ID = "w"
        events = [
            # session s1, older visit v1: 10:00 → 10:05 (should be ignored); entry "/"
            {
                "sessionId": "s1",
                "visitId": "v1",
                "createdAt": "2026-08-01T10:00:00Z",
                "urlPath": "/",
            },
            {"sessionId": "s1", "visitId": "v1", "createdAt": "2026-08-01T10:05:00Z"},
            # s1, latest visit v2: 12:00 → signed_up 12:02 → 12:10 (count stops at 12:02)
            {"sessionId": "s1", "visitId": "v2", "createdAt": "2026-08-01T12:00:00Z"},
            {
                "sessionId": "s1",
                "visitId": "v2",
                "createdAt": "2026-08-01T12:02:00Z",
                "eventName": "signed_up",
            },
            {"sessionId": "s1", "visitId": "v2", "createdAt": "2026-08-01T12:10:00Z"},
            # session s2, single visit, no signup: 09:00 → 09:03; entry "/guide/"
            {
                "sessionId": "s2",
                "visitId": "w1",
                "createdAt": "2026-08-01T09:00:00Z",
                "urlPath": "/guide/",
            },
            {"sessionId": "s2", "visitId": "w1", "createdAt": "2026-08-01T09:03:00Z"},
            # session s3: logged-in member throughout (member_view, never signed up)
            {
                "sessionId": "s3",
                "visitId": "z1",
                "createdAt": "2026-08-01T08:00:00Z",
                "eventName": "member_view",
            },
        ]
        from siteadmin import umami

        with patch("siteadmin.umami._get", return_value={"data": events}):
            out = umami.session_metrics("72h")
        assert out["s1"]["converted"] is True
        assert out["s1"]["last_visit_seconds"] == 120  # 12:00→12:02, not 12:10
        assert out["s1"]["member_only"] is False  # signup session is kept
        assert out["s1"]["entry_path"] == "/"  # landed on the homepage
        assert out["s2"]["converted"] is False
        assert out["s2"]["last_visit_seconds"] == 180  # 09:00→09:03
        assert out["s2"]["member_only"] is False  # guest session is kept
        assert out["s2"]["entry_path"] == "/guide/"  # entered on a non-home page
        assert out["s3"]["member_only"] is True  # pure member session → excluded


@pytest.mark.django_db
class TestUmamiGetRetry:
    """`_get` retries transient 5xx / network blips (Umami Cloud occasionally 500s
    under load) but fails fast on a 4xx and never on a bad JSON body."""

    def _resp(self, payload):
        import io
        import json as _json
        from contextlib import contextmanager

        @contextmanager
        def cm():
            yield io.BytesIO(_json.dumps(payload).encode())

        return cm()

    def _http_error(self, code):
        import urllib.error

        return urllib.error.HTTPError("http://x", code, "err", {}, None)

    def test_retries_transient_5xx_then_succeeds(self, settings):
        settings.UMAMI_API_KEY = "k"
        settings.UMAMI_API_URL = "https://api.umami.is/v1"
        from siteadmin import umami

        calls = {"n": 0}

        def flaky(req, timeout=None):
            calls["n"] += 1
            if calls["n"] < 3:
                raise self._http_error(500)  # two blips, then OK
            return self._resp({"data": [1, 2]})

        with (
            patch("urllib.request.urlopen", side_effect=flaky),
            patch("siteadmin.umami.time.sleep"),  # keep the test instant
        ):
            out = umami._get("/x")
        assert out == {"data": [1, 2]}
        assert calls["n"] == 3  # retried past the two 500s

    def test_gives_up_after_persistent_5xx(self, settings):
        settings.UMAMI_API_KEY = "k"
        settings.UMAMI_API_URL = "https://api.umami.is/v1"
        from siteadmin import umami

        with (
            patch("urllib.request.urlopen", side_effect=self._http_error(500)),
            patch("siteadmin.umami.time.sleep"),
            pytest.raises(umami.UmamiError, match="500"),
        ):
            umami._get("/x")

    def test_4xx_fails_fast_without_retry(self, settings):
        settings.UMAMI_API_KEY = "k"
        settings.UMAMI_API_URL = "https://api.umami.is/v1"
        from siteadmin import umami

        calls = {"n": 0}

        def four04(req, timeout=None):
            calls["n"] += 1
            raise self._http_error(404)

        with (
            patch("urllib.request.urlopen", side_effect=four04),
            patch("siteadmin.umami.time.sleep"),
            pytest.raises(umami.UmamiError, match="404"),
        ):
            umami._get("/x")
        assert calls["n"] == 1  # no retry on a client error
