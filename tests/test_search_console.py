"""Google Search Console proves we own the site by fetching a small file from
it. The file has to answer for anyone, forever: Google re-checks it."""

import pytest
from django.test import Client

pytestmark = pytest.mark.django_db

FILE = "googlebb3a3d160fcc543a.html"


class TestTheVerificationFile:
    def test_it_is_served_to_a_stranger_with_the_body_google_expects(self):
        r = Client().get(f"/{FILE}")
        assert r.status_code == 200
        assert r.content.decode().strip() == f"google-site-verification: {FILE}"

    def test_a_browser_that_carries_the_member_cookie_still_gets_the_file(self):
        client = Client()
        client.cookies["cb_member"] = "true"
        r = client.get(f"/{FILE}", HTTP_ACCEPT="text/html")
        assert r.status_code == 200
        assert FILE in r.content.decode()

    def test_a_file_google_never_gave_us_is_not_vouched_for(self):
        assert Client().get("/google0000000000000000.html").status_code == 404
