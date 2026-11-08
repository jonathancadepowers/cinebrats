"""A member is known by their username (``profile_slug``) and nothing else.

No first or last name is stored by any path that creates or edits an account —
social sign-in, the magic link, the guest import, the settings form — and every
surface that names a member prints the username.
"""

from unittest.mock import patch

import pytest

from accounts.adapters import SocialAccountAdapter
from tests.factories import UserFactory


@pytest.mark.django_db
class TestNothingStoresAName:
    def test_the_settings_form_ignores_name_fields(self, member, member_client):
        member_client.post(
            "/settings/",
            {
                "form": "profile",
                "first_name": "Ada",
                "last_name": "Lovelace",
                "bio": "x",
            },
        )
        member.refresh_from_db()
        assert (member.first_name, member.last_name) == ("", "")
        assert member.bio == "x"

    def test_a_social_sign_in_drops_the_providers_name(self):
        """allauth's default populate_user copies given/family name onto the
        new user; ours clears them before anything is saved."""
        adapter = SocialAccountAdapter()

        class _Account:
            provider = "google"
            extra_data = {}

        class _Login:
            account = _Account()
            email_addresses = []

        with patch(
            "allauth.socialaccount.adapter.DefaultSocialAccountAdapter.populate_user"
        ) as parent:
            user = UserFactory.build(first_name="Grace", last_name="Hopper")
            parent.return_value = user
            out = adapter.populate_user(
                None, _Login(), {"first_name": "Grace", "last_name": "Hopper"}
            )
        assert (out.first_name, out.last_name) == ("", "")

    def test_the_name_accessors_answer_with_the_username(self):
        u = UserFactory(profile_slug="bigblackrobot")
        assert u.get_full_name() == "bigblackrobot"
        assert u.get_short_name() == "bigblackrobot"
        assert u.display_name == "bigblackrobot"

    def test_the_migration_blanks_names_left_from_before(self):
        """The data migration's function, run against a row that still carries
        a name (as every pre-existing member's did), clears it. Called directly:
        the test database already has 0054 applied, so re-migrating to it is a
        no-op."""
        from importlib import import_module

        from django.apps import apps

        u = UserFactory()
        type(u).objects.filter(pk=u.pk).update(first_name="Old", last_name="Name")
        import_module("accounts.migrations.0054_blank_member_names").blank_names(
            apps, None
        )
        u.refresh_from_db()
        assert (u.first_name, u.last_name) == ("", "")


@pytest.mark.django_db
class TestTheUsernameIsWhatShows:
    def test_the_member_page_names_the_member_by_username(self, member, member_client):
        type(member).objects.filter(pk=member.pk).update(first_name="Zyxwvut")
        body = member_client.get(f"/{member.profile_slug}/").content.decode()
        assert f'<div class="about__name">{member.profile_slug}</div>' in body
        assert "Zyxwvut" not in body

    def test_settings_has_no_name_fields_and_leads_with_the_username(
        self, member_client
    ):
        body = member_client.get("/settings/").content.decode()
        assert 'name="first_name"' not in body and 'name="last_name"' not in body
        assert 'id="username-subbox"' in body
        assert body.index('id="username-subbox"') < body.index(">Avatar</h3>")

    def test_the_welcome_toast_points_at_the_username(self, member, member_client):
        member.onboarding_state = 2
        member.save(update_fields=["onboarding_state"])
        body = member_client.get("/canon/").content.decode()
        assert "#username-subbox" in body
