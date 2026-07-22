"""Production readiness: the Apple domain-verification route and the required
env-var system check."""

import pytest

from ops.checks import CRITICAL_ENV, FEATURE_ENV, check_required_env

APPLE_WK = "/.well-known/apple-developer-domain-association.txt"


@pytest.mark.django_db
class TestAppleDomainAssociation:
    def test_404_when_unset(self, anon_client, settings):
        settings.APPLE_DOMAIN_ASSOCIATION = ""
        assert anon_client.get(APPLE_WK).status_code == 404

    def test_serves_token_anonymously_when_set(self, anon_client, settings):
        settings.APPLE_DOMAIN_ASSOCIATION = "sample-apple-token-123"
        r = anon_client.get(APPLE_WK)
        assert r.status_code == 200  # reachable without login (allowlisted prefix)
        assert r["Content-Type"].startswith("text/plain")
        assert r.content.decode() == "sample-apple-token-123"


class TestRequiredEnvCheck:
    def _set_all(self, monkeypatch):
        for name in CRITICAL_ENV + FEATURE_ENV:
            monkeypatch.setenv(name, "x")

    def test_no_op_in_debug(self, settings, monkeypatch):
        settings.DEBUG = True
        monkeypatch.delenv("SECRET_KEY", raising=False)  # would be critical in prod
        assert check_required_env(None) == []

    def test_all_set_is_clean(self, settings, monkeypatch):
        settings.DEBUG = False
        self._set_all(monkeypatch)
        assert check_required_env(None) == []

    def test_missing_critical_is_error(self, settings, monkeypatch):
        settings.DEBUG = False
        self._set_all(monkeypatch)
        monkeypatch.delenv("FIELD_ENCRYPTION_KEY", raising=False)
        issues = check_required_env(None)
        assert any(
            i.id == "ops.E001" and "FIELD_ENCRYPTION_KEY" in i.msg for i in issues
        )
        assert all(i.id != "ops.W001" for i in issues)  # no feature warnings

    def test_missing_feature_is_warning_not_error(self, settings, monkeypatch):
        settings.DEBUG = False
        self._set_all(monkeypatch)
        monkeypatch.delenv("APPLE_CLIENT_ID", raising=False)
        issues = check_required_env(None)
        assert all(i.id != "ops.E001" for i in issues)  # nothing critical failed
        assert any(i.id == "ops.W001" and "APPLE_CLIENT_ID" in i.msg for i in issues)
