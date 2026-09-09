"""The access-control matrix: (anon, member, staff) x (public, member, staff).

One data-driven statement of who may reach what. Default-deny is the rule
(ops.middleware.LoginRequiredMiddleware) — anonymous users see only the
homepage and public profiles; the console (/admin/*) is staff-only via
siteadmin.views.staff_required. A new route added to the wrong tier trips a
test here rather than shipping as a silent access hole.
"""

import pytest

# Public: reachable by everyone, including anonymous visitors. The Guide is
# public because it carries the privacy policy / terms / legal notices, which
# must be reachable without an account (e.g. for Google/Apple sign-in review).
PUBLIC_ROUTES = ["/", "/canon/", "/welcome/", "/guide/"]

# Member-only: any authenticated user; anonymous is bounced to the homepage.
# /logger/ used to be the anonymous rate-10-films/AI-pairing front door; that
# flow is retired (the onboarding wizard's Taste/Top Ten steps cover it now),
# so /logger/ is a signed-in-only batch-logging tool.
MEMBER_ROUTES = [
    "/home/",
    "/settings/",
    "/community/",
    "/logger/",
]

# Staff-only: the admin console. Anonymous and plain members are redirected.
STAFF_ROUTES = [
    "/admin/",
    "/admin/links/",
    "/admin/users/",
    "/admin/lenses/",
    "/admin/collections/",
    "/admin/films/",
    "/admin/scoring/",
    "/admin/jobs/",
    "/admin/guide/",
    "/admin/banners/",
]

REDIRECT = (301, 302)


@pytest.mark.django_db
class TestPublicRoutes:
    @pytest.mark.parametrize("url", PUBLIC_ROUTES)
    def test_anon_gets_200(self, anon_client, url):
        assert anon_client.get(url).status_code == 200, url

    def test_public_profile_open_to_anon(self, anon_client, member):
        assert anon_client.get(f"/{member.profile_slug}/").status_code == 200


@pytest.mark.django_db
class TestMemberRoutes:
    @pytest.mark.parametrize("url", MEMBER_ROUTES)
    def test_anon_redirected(self, anon_client, url):
        assert anon_client.get(url).status_code in REDIRECT, url

    @pytest.mark.parametrize("url", MEMBER_ROUTES)
    def test_member_gets_200(self, member_client, url):
        assert member_client.get(url).status_code == 200, url

    def test_my_profile_redirects_owner_to_public_slug(self, member_client, member):
        # /profile/ is a shim: it bounces the owner to their canonical /<slug>/.
        resp = member_client.get("/profile/")
        assert resp.status_code in REDIRECT
        assert resp.url == f"/{member.profile_slug}/"

    def test_my_profile_redirects_anon(self, anon_client):
        assert anon_client.get("/profile/").status_code in REDIRECT


@pytest.mark.django_db
class TestStaffRoutes:
    @pytest.mark.parametrize("url", STAFF_ROUTES)
    def test_anon_redirected(self, anon_client, url):
        assert anon_client.get(url).status_code in REDIRECT, url

    @pytest.mark.parametrize("url", STAFF_ROUTES)
    def test_member_redirected(self, member_client, url):
        assert member_client.get(url).status_code in REDIRECT, url

    @pytest.mark.parametrize("url", STAFF_ROUTES)
    def test_staff_gets_200(self, staff_client, url):
        assert staff_client.get(url).status_code == 200, url
