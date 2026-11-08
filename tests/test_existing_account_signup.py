"""Signing up with an email/Google/Apple that ALREADY has an account.

That's a log-in, not a sign-up. The wizard's answers are additive everywhere, but
the member has to be told — otherwise a returning member can't tell whether the
wizard just trampled the profile they already had.
"""

import pytest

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

    def test_a_returning_account_keeps_its_bio_and_no_name_is_ever_stored(self):
        user = UserFactory(bio="Watches everything twice.")
        apply_guest_import(
            user,
            films={},
            goals=[],
            paired=False,
            answers={},
            profile={"first_name": "Imposter", "last_name": "X", "bio": "Nope."},
            new_account=False,
        )
        user.refresh_from_db()
        assert user.bio == "Watches everything twice."
        # a name in the payload is ignored outright — members have usernames
        assert (user.first_name, user.last_name) == ("", "")


@pytest.mark.django_db
class TestTheFlushReportsIt:
    def test_a_returning_account_is_flagged(self, member_client):
        """No cb_new_account flag in the session = they signed IN to an account
        that already existed. The client toasts "we kept your profile as it was"."""
        j = member_client.post(
            "/guest/import/", data="{}", content_type="application/json"
        ).json()
        assert j["returning"] is True

    def test_a_fresh_account_is_not(self, member_client):
        """allauth's user_signed_up sets the flag at creation (accounts.signals);
        the flush pops it, so a brand-new account is never called 'returning'."""
        session = member_client.session
        session["cb_new_account"] = True
        session.save()
        j = member_client.post(
            "/guest/import/", data="{}", content_type="application/json"
        ).json()
        assert j["returning"] is False

    def test_the_flag_is_one_shot(self, member_client):
        """Popped on use — a later flush must not keep claiming it's a sign-up."""
        session = member_client.session
        session["cb_new_account"] = True
        session.save()
        member_client.post("/guest/import/", data="{}", content_type="application/json")
        j = member_client.post(
            "/guest/import/", data="{}", content_type="application/json"
        ).json()
        assert j["returning"] is True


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

    def test_the_request_step_says_when_an_email_already_has_an_account(self, client):
        """A DELIBERATE trade: this reveals whether an address is registered (it
        is account enumeration), because someone typing the email they signed up
        with should be told at the point of typing it rather than after following
        a link. The link is sent either way — it logs them into the account."""
        UserFactory(email="known@example.com")
        known = client.post(
            "/accounts/email/",
            data='{"email": "known@example.com"}',
            content_type="application/json",
        ).json()
        unknown = client.post(
            "/accounts/email/",
            data='{"email": "stranger@example.com"}',
            content_type="application/json",
        ).json()
        assert known == {"ok": True, "existing": True}
        assert unknown == {"ok": True, "existing": False}

    def test_it_matches_case_insensitively(self, client):
        UserFactory(email="mixed@example.com")
        j = client.post(
            "/accounts/email/",
            data='{"email": "MiXeD@Example.com"}',
            content_type="application/json",
        ).json()
        assert j["existing"] is True

    def test_a_throttled_request_still_reports_it(self, client):
        """Over budget the view pretends it sent — it must not also start
        claiming the address is free."""
        from accounts.magiclink import MAX_PER_EMAIL_PER_HOUR

        UserFactory(email="busy@example.com")
        for _ in range(MAX_PER_EMAIL_PER_HOUR + 1):
            last = client.post(
                "/accounts/email/",
                data='{"email": "busy@example.com"}',
                content_type="application/json",
            ).json()
        assert last == {"ok": True, "existing": True}


@pytest.mark.django_db
class TestTheSignalDrivesIt:
    def test_a_real_signup_sets_the_flag(self, client):
        """End to end through the magic link, which fires user_signed_up for a
        new account exactly as a Google/Apple sign-up does."""
        from accounts.models import MagicLinkToken

        _t, raw = MagicLinkToken.issue("first-timer@example.com")
        client.post(f"/accounts/email/verify/{raw}/", follow=True)
        # the flush would pop it; before that it's sitting in the session
        assert client.session.get("cb_new_account") is True

    def test_signing_back_in_does_not(self, client):
        from accounts.models import MagicLinkToken

        UserFactory(email="known-face@example.com")
        _t, raw = MagicLinkToken.issue("known-face@example.com")
        client.post(f"/accounts/email/verify/{raw}/", follow=True)
        assert client.session.get("cb_new_account") is None
