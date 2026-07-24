"""OriginVerifyMiddleware — refuse direct-to-origin requests that bypass Cloudflare.

Cloudflare injects the ``X-Origin-Verify`` header (a Transform Rule) on every
proxied request; a direct hit to the Heroku origin lacks it. Enforcement is
gated on ``DEBUG`` off AND ``ORIGIN_SHARED_SECRET`` set, so it's inert in dev/CI
and can be shipped before the secret exists (rollout-safe).
"""

import pytest
from django.test import override_settings

SECRET = "origin-verify-test-token-abc123"


@pytest.mark.django_db
class TestOriginVerify:
    @override_settings(DEBUG=False, ORIGIN_SHARED_SECRET=SECRET)
    def test_missing_header_is_forbidden(self, anon_client):
        # a direct-to-origin request carries no Cloudflare header -> refused
        assert anon_client.get("/").status_code == 403

    @override_settings(DEBUG=False, ORIGIN_SHARED_SECRET=SECRET)
    def test_wrong_header_is_forbidden(self, anon_client):
        assert anon_client.get("/", HTTP_X_ORIGIN_VERIFY="nope").status_code == 403

    @override_settings(DEBUG=False, ORIGIN_SHARED_SECRET=SECRET)
    def test_correct_header_passes(self, anon_client):
        # a real Cloudflare request presents the secret -> normal 200 homepage
        resp = anon_client.get("/", HTTP_X_ORIGIN_VERIFY=SECRET)
        assert resp.status_code == 200

    @override_settings(DEBUG=False, ORIGIN_SHARED_SECRET="")
    def test_inert_when_secret_unset(self, anon_client):
        # rollout-safe: no secret configured -> nothing is blocked
        assert anon_client.get("/").status_code == 200

    @override_settings(DEBUG=True, ORIGIN_SHARED_SECRET=SECRET)
    def test_inert_in_debug(self, anon_client):
        # local dev (DEBUG on) never requires the header, even if a secret leaks in
        assert anon_client.get("/").status_code == 200
