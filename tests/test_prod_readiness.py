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


@pytest.mark.django_db
class TestConfigManifest:
    def test_seeded_config_is_present_after_migrations(self):
        # The test DB has all migrations applied, so every SEEDED requirement must
        # be satisfied — this catches a config dependency that was never given a
        # seed migration. (ENV items like LLM keys are excluded: they're blank in
        # the test DB by design.)
        from ops.config_manifest import seeded_missing

        missing = seeded_missing()
        assert missing == [], f"unseeded config: {[r['label'] for r in missing]}"

    def test_check_command_passes_on_seeded_db(self):
        from django.core.management import call_command

        from ops.config_manifest import seeded_missing

        # ENV items (LLM keys) are blank in tests but must NOT fail the gate.
        call_command(
            "check_config", "--check"
        )  # raises CommandError only on seeded miss
        assert seeded_missing() == []  # the gate's pass condition, made explicit

    def test_check_command_fails_when_seeded_missing(self):
        import io

        from django.core.management import call_command
        from django.core.management.base import CommandError

        from ops.models import Setting

        Setting.objects.filter(key="campaign_votes_required").delete()
        with pytest.raises(CommandError, match="campaign_votes_required"):
            call_command("check_config", "--check", stdout=io.StringIO())

    def test_blank_llm_key_is_env_and_never_fails_gate(self):
        # A blank LLM API key (per-env secret) shows as ENV, missing — but ENV
        # misses never make the --check gate fail.
        from ops.config_manifest import ENV, SEEDED, evaluate, seeded_missing

        rows = evaluate()
        llm = [r for r in rows if r["category"] == "LLM API keys"]
        assert llm, "expected seeded LLM rows"
        assert all(r["kind"] == ENV for r in llm)
        # None of the LLM rows can appear among the gate-failing seeded misses.
        assert all(r["category"] != "LLM API keys" for r in seeded_missing(rows))
        assert all(r["kind"] == SEEDED for r in seeded_missing(rows))

    def test_config_health_page_renders_for_staff(self, staff_client):
        r = staff_client.get("/admin/config-health/")
        assert r.status_code == 200
        assert b"Config Health" in r.content

    def test_config_completeness_check_no_op_in_debug(self, settings):
        settings.DEBUG = True
        from ops.checks import check_config_completeness

        assert check_config_completeness(None) == []

    def test_config_health_badge_counts_seeded_misses(self, staff):
        """The admin nav badge reflects the count of missing SEEDED config, only
        for /admin/ staff requests, and never on the public site."""
        from django.contrib.auth.models import AnonymousUser
        from django.test import RequestFactory

        from ops.config_manifest import seeded_missing
        from ops.context_processors import config_health_badge

        rf = RequestFactory()
        # Public path → no badge at all.
        assert config_health_badge(rf.get("/")) == {}
        # Admin path but anonymous → no badge.
        anon_req = rf.get("/admin/")
        anon_req.user = AnonymousUser()
        assert config_health_badge(anon_req) == {}
        # Admin staff request → count equals the seeded-missing tally (0 on a
        # fully-migrated/seeded test DB).
        req = rf.get("/admin/")
        req.user = staff
        assert config_health_badge(req) == {"config_missing": len(seeded_missing())}


def _setting_keys_used_in_code():
    """Every literal ``ops.Setting`` key read anywhere in the app source — matches
    ``Setting.get/lines/choice("key"...)`` and the ``_setting_int("key"...)``
    wrapper. Reads whole files (so multi-line calls, where the key is on the next
    line, are caught). Returns {key: "path:line"} for a helpful failure message."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    pattern = re.compile(
        r"""(?:Setting\.(?:get|lines|choice)|_setting_int)\(\s*["']([a-z0-9_]+)["']"""
    )
    found = {}
    for py in root.rglob("*.py"):
        parts = set(py.parts)
        if ".venv" in parts or "migrations" in parts or py.name == Path(__file__).name:
            continue
        text = py.read_text(encoding="utf-8")
        for m in pattern.finditer(text):
            key = m.group(1)
            if key not in found:  # first occurrence wins for the report
                line = text.count("\n", 0, m.start()) + 1
                found[key] = f"{py.relative_to(root)}:{line}"
    return found


def test_every_code_setting_is_registered():
    """The loop-closer: a Setting key you read in code MUST be registered in the
    config manifest — REQUIRED_SETTINGS (which the seeded-config test then forces a
    migration for) or OPTIONAL_SETTINGS (a conscious "has a fallback, won't seed").
    A brand-new key in neither fails here, so it can't silently ship unseeded."""
    from ops.config_manifest import OPTIONAL_SETTINGS, REQUIRED_SETTINGS

    registered = set(REQUIRED_SETTINGS) | set(OPTIONAL_SETTINGS)
    used = _setting_keys_used_in_code()
    unregistered = {k: loc for k, loc in used.items() if k not in registered}
    assert not unregistered, (
        "Setting key(s) read in code but not registered in ops/config_manifest.py:\n"
        + "\n".join(f"  • {k}  ({loc})" for k, loc in sorted(unregistered.items()))
        + "\n\nAdd each to REQUIRED_SETTINGS (and a seed migration) if the app "
        "depends on it, or to OPTIONAL_SETTINGS if it has a safe code fallback."
    )
