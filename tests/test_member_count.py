"""``GET /stats/members.json`` — the public count of registered members.

One number, readable without an account, so sign-ups can be watched from
outside the site. It must never grow a second field by accident: the count is
public, nothing else about the members is.
"""

import pytest

from accounts.models import validate_profile_slug
from tests.factories import UserFactory

URL = "/stats/members.json"


@pytest.mark.django_db
class TestMemberCount:
    def test_anyone_can_read_it(self, client):
        UserFactory.create_batch(3)
        r = client.get(URL)
        assert r.status_code == 200
        assert r["Content-Type"].startswith("application/json")
        assert r.json() == {"members": 3}

    def test_it_counts_every_registered_account(self, client):
        UserFactory(is_active=False)
        UserFactory(profile_private=True)
        UserFactory(is_staff=True)
        assert client.get(URL).json()["members"] == 3

    def test_it_says_nothing_else_about_them(self, client):
        UserFactory(email="someone@example.com", profile_slug="someone")
        body = client.get(URL).content.decode()
        assert set(client.get(URL).json()) == {"members"}
        assert "someone" not in body

    def test_a_returning_members_browser_is_not_sent_to_welcome(self, client):
        client.cookies["cb_member"] = "true"
        assert client.get(URL, headers={"Accept": "text/html"}).status_code == 200

    def test_it_is_read_only(self, client):
        assert client.post(URL).status_code == 405

    def test_it_is_not_cached_for_long(self, client):
        assert client.get(URL)["Cache-Control"] == "public, max-age=60"

    def test_no_member_can_take_the_address(self):
        assert validate_profile_slug("stats")[1]
