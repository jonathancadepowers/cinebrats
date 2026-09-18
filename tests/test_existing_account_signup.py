"""Signing up with an email/Google/Apple that ALREADY has an account.

That's a log-in, not a sign-up. The wizard's answers are additive everywhere, but
the member has to be told — otherwise a returning member can't tell whether the
wizard just trampled the profile they already had.
"""

from datetime import timedelta

import pytest
from django.utils import timezone

from accounts.models import MagicLinkToken
from catalog.views import apply_guest_import
from tests.factories import UserFactory


@pytest.mark.django_db
class TestNothingIsOverwritten:
    def test_a_returning_account_keeps_its_avatar(self):
        """The avatar is the one field the flush would otherwise overwrite: a
        fresh account's is a random placeholder, a returning one's is a choice."""
        user = UserFactory(avatar="ghost")
        apply_guest_import(
            user,
            films={},
            goals=[],
            paired=False,
            answers={},
            profile={"avatar": "alien"},
            new_account=False,
        )
        user.refresh_from_db()
        assert user.avatar == "ghost"

    def test_a_brand_new_account_takes_the_wizard_avatar(self):
        user = UserFactory(avatar="ghost")
        apply_guest_import(
            user,
            films={},
            goals=[],
            paired=False,
            answers={},
            profile={"avatar": "alien"},
            new_account=True,
        )
        user.refresh_from_db()
        assert user.avatar == "alien"

    def test_a_returning_account_keeps_its_name_and_bio(self):
        user = UserFactory(first_name="Ada", bio="Watches everything twice.")
        apply_guest_import(
            user,
            films={},
            goals=[],
            paired=False,
            answers={},
            profile={"first_name": "Imposter", "bio": "Nope."},
            new_account=False,
        )
        user.refresh_from_db()
        assert user.first_name == "Ada"
        assert user.bio == "Watches everything twice."


@pytest.mark.django_db
class TestTheFlushReportsIt:
    def test_a_returning_account_is_flagged(self, member, member_client):
        """The client uses this to toast "we kept your profile as it was"."""
        member.date_joined = timezone.now() - timedelta(days=30)
        member.save(update_fields=["date_joined"])
        j = member_client.post(
            "/guest/import/", data="{}", content_type="application/json"
        ).json()
        assert j["returning"] is True

    def test_a_fresh_account_is_not(self, member, member_client):
        member.date_joined = timezone.now()
        member.save(update_fields=["date_joined"])
        j = member_client.post(
            "/guest/import/", data="{}", content_type="application/json"
        ).json()
        assert j["returning"] is False


@pytest.mark.django_db
class TestMagicLinkIntoAnExistingAccount:
    def test_it_signs_in_rather_than_creating_a_second_account(self, client):
        from django.contrib.auth import get_user_model

        User = get_user_model()
        existing = UserFactory(email="taken@example.com", avatar="ghost")
        _t, raw = MagicLinkToken.issue(
            "taken@example.com", guest_payload={"profile": {"avatar": "alien"}}
        )

        r = client.post(f"/accounts/email/verify/{raw}/", follow=True)

        assert r.status_code == 200
        assert User.objects.filter(email__iexact="taken@example.com").count() == 1
        existing.refresh_from_db()
        assert existing.avatar == "ghost"  # their choice survived

    def test_the_member_is_told(self, client):
        UserFactory(email="taken2@example.com")
        _t, raw = MagicLinkToken.issue("taken2@example.com")
        r = client.post(f"/accounts/email/verify/{raw}/", follow=True)
        flashes = [m.message for m in r.context["messages"]]
        assert any("already had a CineBrats account" in m for m in flashes)

    def test_a_brand_new_email_says_nothing_of_the_sort(self, client):
        _t, raw = MagicLinkToken.issue("brand-new@example.com")
        r = client.post(f"/accounts/email/verify/{raw}/", follow=True)
        flashes = [m.message for m in r.context["messages"]]
        assert not any("already had a CineBrats account" in m for m in flashes)

    def test_the_request_step_never_reveals_whether_an_email_is_registered(
        self, client
    ):
        """Enumeration guard: the response must look identical either way."""
        UserFactory(email="known@example.com")
        known = client.post(
            "/accounts/email/",
            data='{"email": "known@example.com"}',
            content_type="application/json",
        )
        unknown = client.post(
            "/accounts/email/",
            data='{"email": "stranger@example.com"}',
            content_type="application/json",
        )
        assert known.status_code == unknown.status_code
        assert known.json() == unknown.json()
