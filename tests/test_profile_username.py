"""The member-chosen profile username (/settings → My username).

The username is the address of a member's public page. It is auto-minted from the
email local-part at sign-up (see accounts.models.base_profile_slug); this covers
the member changing it afterwards, and — the point of the feature — that a
conflicting or reserved username is refused rather than silently taken.
"""

import pytest

from accounts.models import validate_profile_slug
from tests.factories import UserFactory


@pytest.mark.django_db
class TestValidator:
    def test_normalizes_to_the_slug_that_would_be_saved(self):
        slug, err = validate_profile_slug("Jon Powers!")
        assert (slug, err) == ("jon-powers", None)

    def test_rejects_a_taken_username(self):
        UserFactory(profile_slug="taken-one")
        slug, err = validate_profile_slug("Taken One")
        assert slug == "taken-one"
        assert err == "Someone already has that one."

    def test_a_member_keeps_their_own_username(self):
        u = UserFactory(profile_slug="mine")
        assert validate_profile_slug("mine", user=u) == ("mine", None)

    def test_rejects_a_reserved_route(self):
        _slug, err = validate_profile_slug("settings")
        assert "reserved" in err

    def test_rejects_too_short_and_empty(self):
        assert validate_profile_slug("ab")[1].startswith("Too short")
        assert validate_profile_slug("  ")[1].startswith("Enter a username")
        assert validate_profile_slug("!!!")[1].startswith("Enter a username")

    def test_trims_to_the_maximum(self):
        slug, err = validate_profile_slug("x" * 80)
        assert err is None and len(slug) == 30


@pytest.mark.django_db
class TestUsernameCheckEndpoint:
    def test_reports_available(self, member_client):
        j = member_client.get("/settings/username-check/?username=Brand New").json()
        assert j["ok"] is True and j["slug"] == "brand-new"

    def test_reports_taken(self, member_client):
        UserFactory(profile_slug="already-here")
        j = member_client.get("/settings/username-check/?username=already-here").json()
        assert j["ok"] is False and j["error"] == "Someone already has that one."

    def test_own_username_is_flagged_as_current(self, member, member_client):
        j = member_client.get(
            f"/settings/username-check/?username={member.profile_slug}"
        ).json()
        assert j["ok"] is True and j["current"] is True

    def test_requires_login(self, client):
        r = client.get("/settings/username-check/?username=x")
        assert r.status_code in (302, 403)


@pytest.mark.django_db
class TestSavingTheUsername:
    def _post(self, client, **extra):
        data = {"form": "profile", "first_name": "", "last_name": ""}
        data.update(extra)
        return client.post("/settings/", data, follow=True)

    def test_changing_the_username_moves_the_page(self, member, member_client):
        self._post(member_client, profile_slug="New Name")
        member.refresh_from_db()
        assert member.profile_slug == "new-name"
        assert member_client.get("/new-name/").status_code == 200

    def test_a_taken_username_is_refused_and_says_so(self, member, member_client):
        UserFactory(profile_slug="spoken-for")
        was = member.profile_slug
        body = self._post(member_client, profile_slug="spoken-for").content.decode()
        member.refresh_from_db()
        assert member.profile_slug == was  # unchanged
        assert "Username not changed" in body
        assert "Settings saved." not in body

    def test_a_reserved_username_is_refused(self, member, member_client):
        was = member.profile_slug
        self._post(member_client, profile_slug="canon")
        member.refresh_from_db()
        assert member.profile_slug == was

    def test_an_empty_field_leaves_the_username_alone(self, member, member_client):
        was = member.profile_slug
        self._post(member_client, profile_slug="")
        member.refresh_from_db()
        assert member.profile_slug == was

    def test_saving_other_fields_does_not_disturb_it(self, member, member_client):
        was = member.profile_slug
        self._post(member_client, first_name="Ada", profile_slug=was)
        member.refresh_from_db()
        assert member.profile_slug == was and member.first_name == "Ada"

    def test_the_field_is_on_the_settings_page(self, member_client):
        body = member_client.get("/settings/").content.decode()
        assert 'name="profile_slug"' in body
        assert "cinebrats.com/" in body
