"""The notify_new_visitors job: emails one alert per NEW, settled, homepage-entry
visitor session recorded by Umami. Umami's network chokepoint is mocked (the suite
blocks sockets); email uses the locmem backend (django.core.mail.outbox)."""

from unittest.mock import patch

import pytest
from django.core import mail
from django.core.management import call_command

from ops.models import InfraNotification, Log, Setting
from tests.factories import UserFactory

# Clock is frozen (via the frozen_time fixture) to 2026-01-01 12:00:00 UTC.
# "Settled" = last activity older than SETTLE_MINUTES (15m) ago, i.e. <= 11:45.
_OLD = "2026-01-01T11:00:00Z"  # started + ended well before the settle cutoff
_OLD_LAST = "2026-01-01T11:05:00Z"
_RECENT = "2026-01-01T11:59:00Z"  # active within the last minute -> not settled
# A baseline watermark before _OLD, so the emailing tests exercise the normal
# path rather than the once-only first-run initialization branch.
_BASELINE = "2026-01-01T00:00:00Z"


def _run(sessions, metrics, *, baseline=True, **kw):
    if baseline:
        Setting.objects.update_or_create(
            key="visitor_notify_after", defaults={"value": _BASELINE}
        )
    with (
        patch("siteadmin.umami.is_configured", return_value=True),
        patch("siteadmin.umami.list_sessions", return_value=(sessions, False)),
        patch("siteadmin.umami.session_metrics", return_value=metrics),
    ):
        call_command("notify_new_visitors", **kw)


@pytest.mark.django_db
class TestNotifyNewVisitors:
    def test_first_run_initializes_watermark_without_emailing(self, frozen_time):
        # No watermark yet: the pre-existing backlog must NOT be emailed.
        sessions = [{"id": "a", "firstAt": _OLD, "lastAt": _OLD_LAST, "events": 9}]
        metrics = {"a": {"entry_path": "/", "member_only": False, "converted": True}}
        _run(sessions, metrics, baseline=False)
        assert len(mail.outbox) == 0
        assert Setting.get("visitor_notify_after")  # mark now set
        # A subsequent run with the same (now-old) sessions still emails nothing.
        _run(sessions, metrics, baseline=False)
        assert len(mail.outbox) == 0

    def test_emails_a_new_settled_homepage_visitor(self, frozen_time):
        sessions = [
            {"id": "a", "firstAt": _OLD, "lastAt": _OLD_LAST, "events": 4},
        ]
        metrics = {"a": {"entry_path": "/", "member_only": False, "converted": True}}
        _run(sessions, metrics)

        assert len(mail.outbox) == 1
        msg = mail.outbox[0]
        # recipient = the seeded admin_email Setting.
        assert msg.to == [Setting.get("admin_email")]
        assert "New visitor: Triggered 4 events. Did convert." in msg.body
        assert "https://cinebrats.com/admin" in msg.body
        # high-water mark advanced to the session start; a re-run emails nothing.
        assert Setting.get("visitor_notify_after")
        _run(sessions, metrics, baseline=False)  # keep the advanced mark
        assert len(mail.outbox) == 1

    def test_did_not_convert_wording(self, frozen_time):
        sessions = [{"id": "a", "firstAt": _OLD, "lastAt": _OLD_LAST, "events": 2}]
        metrics = {"a": {"entry_path": "/", "member_only": False, "converted": False}}
        _run(sessions, metrics)
        assert "Triggered 2 events. Did not convert." in mail.outbox[0].body

    def test_excludes_non_homepage_and_member_only(self, frozen_time):
        sessions = [
            {"id": "guide", "firstAt": _OLD, "lastAt": _OLD_LAST, "events": 5},
            {"id": "member", "firstAt": _OLD, "lastAt": _OLD_LAST, "events": 5},
            {"id": "home", "firstAt": _OLD, "lastAt": _OLD_LAST, "events": 1},
        ]
        metrics = {
            "guide": {"entry_path": "/guide/", "member_only": False},
            "member": {"entry_path": "/", "member_only": True},
            "home": {"entry_path": "/", "member_only": False, "converted": False},
        }
        _run(sessions, metrics)
        assert len(mail.outbox) == 1  # only the homepage guest

    def test_unsettled_session_is_deferred_not_skipped(self, frozen_time):
        sessions = [
            {"id": "live", "firstAt": _RECENT, "lastAt": _RECENT, "events": 1},
        ]
        metrics = {"live": {"entry_path": "/", "member_only": False}}
        _run(sessions, metrics)
        assert len(mail.outbox) == 0  # too fresh — no email, mark not advanced
        assert Setting.get("visitor_notify_after") == _BASELINE

    def test_no_recipient_warns_and_sends_nothing(self, frozen_time):
        # no admin_email Setting and no superuser -> no recipient at all
        Setting.objects.filter(key="admin_email").delete()
        sessions = [{"id": "a", "firstAt": _OLD, "lastAt": _OLD_LAST, "events": 1}]
        metrics = {"a": {"entry_path": "/", "member_only": False}}
        _run(sessions, metrics)
        assert len(mail.outbox) == 0
        assert Log.objects.filter(
            source="notify_new_visitors", result=Log.Result.WARNING
        ).exists()

    def test_falls_back_to_superuser_when_setting_blank(self, frozen_time):
        Setting.objects.filter(key="admin_email").delete()
        UserFactory(is_superuser=True, email="owner@cinebrats.com")
        sessions = [{"id": "a", "firstAt": _OLD, "lastAt": _OLD_LAST, "events": 1}]
        metrics = {"a": {"entry_path": "/", "member_only": False}}
        _run(sessions, metrics)
        assert mail.outbox[0].to == ["owner@cinebrats.com"]

    def test_umami_failure_routes_to_infra_notification(self, frozen_time):
        from siteadmin.umami import UmamiError

        with (
            patch("siteadmin.umami.is_configured", return_value=True),
            patch("siteadmin.umami.list_sessions", side_effect=UmamiError("boom")),
        ):
            call_command("notify_new_visitors")
        assert len(mail.outbox) == 0
        assert InfraNotification.objects.filter(source="notify_new_visitors").exists()
        assert Log.objects.filter(
            source="notify_new_visitors", result=Log.Result.ERROR
        ).exists()

    def test_dry_run_sends_nothing_and_leaves_mark(self, frozen_time):
        sessions = [{"id": "a", "firstAt": _OLD, "lastAt": _OLD_LAST, "events": 3}]
        metrics = {"a": {"entry_path": "/", "member_only": False}}
        _run(sessions, metrics, baseline=False, dry_run=True)
        assert len(mail.outbox) == 0
        assert Setting.get("visitor_notify_after", "") == ""
