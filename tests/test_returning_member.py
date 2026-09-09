"""ReturningMemberMiddleware: a logged-out member (carrying the cb_member cookie)
is sent to the marketing homepage; the cookie is kept in sync with their opt-out
preference; and the /settings toggle drives that preference."""

import pytest
from django.urls import reverse

HTML = {"HTTP_ACCEPT": "text/html,application/xhtml+xml"}


@pytest.mark.django_db
class TestReturningMemberRedirect:
    def test_anon_with_cookie_on_home_is_sent_to_welcome(self, client):
        client.cookies["cb_member"] = "true"
        r = client.get("/", **HTML)
        assert r.status_code == 302
        # ?next= carries the original destination through, so signing back in
        # from /welcome can return the member to where they were headed.
        assert r["Location"] == f"{reverse('welcome')}?next=%2F"

    def test_anon_with_cookie_on_the_browse_tool_is_sent_to_welcome(self, client):
        """The member browse tool still nudges a returning member to sign in."""
        client.cookies["cb_member"] = "true"
        r = client.get("/canon/browse/", **HTML)
        assert r.status_code == 302
        assert r["Location"] == f"{reverse('welcome')}?next=%2Fcanon%2Fbrowse%2F"

    def test_the_public_canon_page_is_exempt(self, client):
        """It's the breadcrumb target from every collection page and a search
        landing spot, so a logged-out member must get the page, not a bounce."""
        client.cookies["cb_member"] = "true"
        assert client.get("/canon/", **HTML).status_code == 200

    def test_welcome_itself_is_not_redirected(self, client):
        client.cookies["cb_member"] = "true"
        assert client.get(reverse("welcome"), **HTML).status_code == 200

    def test_guide_is_exempt_for_cookie_holders(self, client):
        # A returning member (cb_member) must still be able to read the Guide
        # (legal/privacy) while logged out — it is NOT bounced to /welcome.
        client.cookies["cb_member"] = "true"
        assert client.get("/guide/", **HTML).status_code == 200

    def test_public_profile_renders_for_a_logged_out_member(self, client):
        # A shared profile link must render for everyone — a logged-out member
        # (cb_member cookie) viewing a public profile is NOT bounced to /welcome.
        from tests.factories import UserFactory

        member = UserFactory()
        client.cookies["cb_member"] = "true"
        r = client.get(f"/{member.profile_slug}/", **HTML)
        assert r.status_code == 200

    def test_anon_without_cookie_sees_the_logger(self, client):
        # No cookie → normal public front door (the Logger at "/"), not /welcome.
        assert client.get("/", **HTML).status_code == 200

    def test_non_html_request_is_not_redirected(self, client):
        # XHR/JSON/asset fetches (no text/html Accept) must pass through untouched.
        client.cookies["cb_member"] = "true"
        assert client.get("/", HTTP_ACCEPT="application/json").status_code == 200

    def test_authenticated_user_is_never_redirected_to_welcome(self, member_client):
        member_client.cookies["cb_member"] = "true"
        r = member_client.get("/", **HTML)
        # Logged in → the Logger routes them to /canon, never to /welcome.
        assert r.status_code == 302
        assert "welcome" not in r["Location"]


@pytest.mark.django_db
class TestWelcomeNextCarriesThrough:
    """The destination a returning member was bounced away from rides along
    as ?next= on /welcome, so signing back in from there returns them to it
    instead of the generic post-login default."""

    def test_an_unsafe_next_falls_back_to_canon(self, client):
        body = client.get("/welcome/?next=https://evil.example/").content.decode()
        assert "evil.example" not in body

    def test_google_login_link_carries_next(self, client):
        body = client.get("/welcome/?next=/logger/").content.decode()
        assert "next=%2Flogger%2F" in body

    def test_with_no_next_falls_back_to_canon(self, client):
        body = client.get("/welcome/").content.decode()
        assert "next=%2Fcanon%2F" in body


@pytest.mark.django_db
class TestMemberCookieUpkeep:
    def test_cookie_is_set_for_a_signed_in_member(self, member_client):
        r = member_client.get("/canon/", **HTML)
        assert r.cookies.get("cb_member")
        assert r.cookies["cb_member"].value == "true"

    def test_cookie_not_set_again_when_already_present(self, member_client):
        member_client.cookies["cb_member"] = "true"
        r = member_client.get("/canon/", **HTML)
        assert "cb_member" not in r.cookies  # no redundant Set-Cookie

    def test_cookie_deleted_when_member_opted_out(self, member, member_client):
        member.member_cookie_disabled = True
        member.save(update_fields=["member_cookie_disabled"])
        member_client.cookies["cb_member"] = "true"
        r = member_client.get("/canon/", **HTML)
        # delete_cookie expires it immediately.
        assert r.cookies["cb_member"].value == ""
        assert r.cookies["cb_member"]["max-age"] == 0

    def test_opted_out_member_gets_no_cookie(self, member, member_client):
        member.member_cookie_disabled = True
        member.save(update_fields=["member_cookie_disabled"])
        r = member_client.get("/canon/", **HTML)
        assert "cb_member" not in r.cookies  # never set for an opted-out member


@pytest.mark.django_db
class TestMemberCookieSetting:
    URL = "account_settings"

    def test_opt_out_persists_and_clears_cookie(self, member, member_client):
        member_client.cookies["cb_member"] = "true"
        # Unchecked box → "member_cookie" absent from POST → opt out.
        r = member_client.post(reverse(self.URL), {"form": "member_cookie"})
        assert r.status_code == 302  # redirects back to settings
        member.refresh_from_db()
        assert member.member_cookie_disabled is True
        # the cookie is cleared on the very response
        assert r.cookies["cb_member"].value == ""

    def test_opt_back_in(self, member, member_client):
        member.member_cookie_disabled = True
        member.save(update_fields=["member_cookie_disabled"])
        member_client.post(
            reverse(self.URL), {"form": "member_cookie", "member_cookie": "on"}
        )
        member.refresh_from_db()
        assert member.member_cookie_disabled is False

    def test_settings_page_shows_the_toggle(self, member_client):
        body = member_client.get(reverse(self.URL)).content.decode()
        assert 'name="member_cookie"' in body
        assert "Remember this device" in body
