"""User presence: LastSeenMiddleware stamps `last_seen_at` (throttled) on authed
requests, and the /admin Users page surfaces an "online now" indicator."""

from datetime import timedelta

import pytest
from django.contrib.auth.models import AnonymousUser
from django.urls import reverse
from django.utils import timezone

from ops.middleware import LastSeenMiddleware
from tests.factories import UserFactory


def _run(user):
    """Invoke the middleware with a fake request carrying ``user``."""
    mw = LastSeenMiddleware(lambda r: "response")
    request = type("Req", (), {"user": user})()
    return mw(request)


@pytest.mark.django_db
class TestLastSeenMiddleware:
    def test_stamps_on_first_authenticated_request(self, member):
        assert member.last_seen_at is None
        _run(member)
        member.refresh_from_db()
        assert member.last_seen_at is not None

    def test_skips_write_within_throttle(self, member):
        recent = timezone.now()
        type(member).objects.filter(pk=member.pk).update(last_seen_at=recent)
        member.refresh_from_db()
        _run(member)  # user was just seen → no rewrite
        member.refresh_from_db()
        assert member.last_seen_at == recent

    def test_writes_again_once_stale(self, member):
        old = timezone.now() - timedelta(seconds=LastSeenMiddleware.THROTTLE + 5)
        type(member).objects.filter(pk=member.pk).update(last_seen_at=old)
        member.refresh_from_db()
        _run(member)
        member.refresh_from_db()
        assert member.last_seen_at > old

    def test_anonymous_request_is_ignored(self):
        assert _run(AnonymousUser()) == "response"  # no error, passes through

    def test_stamped_through_a_real_request(self, member, member_client):
        # Regression: request.user is a SimpleLazyObject, so type(user) is NOT the
        # User class — the write must use the concrete model. Exercise the full
        # middleware stack (a plain unit call with a concrete user missed this).
        assert member.last_seen_at is None
        member_client.get("/canon/")
        member.refresh_from_db()
        assert member.last_seen_at is not None


@pytest.mark.django_db
def test_users_page_shows_online_and_last_seen(staff_client):
    UserFactory(email="online@example.com", last_seen_at=timezone.now())
    UserFactory(
        email="stale@example.com",
        last_seen_at=timezone.now() - timedelta(hours=2),
    )
    body = staff_client.get(reverse("siteadmin:users_list")).content.decode()
    assert "Last seen" in body  # the new column header
    assert "Online now" in body  # the recently-seen user is flagged online
    assert "Slug" in body  # the profile-slug column header
    assert 'href="/online/"' in body  # the user's slug links to their public profile
