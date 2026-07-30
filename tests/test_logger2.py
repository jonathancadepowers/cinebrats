"""/logger2 — the experimental taste→Collection pairing front door. Covers the
page render, the public pairing endpoint (validation / success / failure /
throttle), and the pairing service itself (LLM mocked)."""

from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet

from ai.pairing import PairingError, _parse_picks, pair_collections
from tests.factories import CollectionFactory, FilmFactory, LensFactory


@pytest.mark.django_db
class TestLogger2Page:
    def test_renders_for_guest_with_pairing_ui(self, client):
        body = client.get("/logger2/").content.decode()
        assert body.count("</html>")  # rendered
        assert "learns your taste in film" in body  # the value prop
        assert "data-l2-modal" in body  # the pairing modal
        assert "data-l2-prog" in body  # the progress bar
        assert "/logger2/pair/" in body  # wired to the endpoint
        # the /logger canon-nudge is intentionally NOT on /logger2
        assert "data-canon-nudge" not in body

    def test_existing_logger_untouched(self, client):
        # the homepage / and /logger keep the old flow (no pairing UI)
        for path in ("/", "/logger/"):
            body = client.get(path).content.decode()
            assert "data-l2-modal" not in body
            assert "learns your taste in film" not in body


@pytest.mark.django_db
class TestLogger2PairEndpoint:
    URL = "/logger2/pair/"

    def _post(self, client, payload):
        import json

        return client.post(
            self.URL, data=json.dumps(payload), content_type="application/json"
        )

    def test_needs_ten_ratings(self, client):
        r = self._post(client, {"ratings": {"1": 0.8}, "answers": {}})
        assert r.status_code == 400
        assert r.json()["error"] == "need_more"

    def test_bad_body_400(self, client):
        r = client.post(self.URL, data="not json", content_type="application/json")
        assert r.status_code == 400

    def test_success_returns_picks(self, client):
        ratings = {str(i): 0.7 for i in range(1, 11)}
        picks = [
            {
                "name": "French New Wave",
                "slug": "fnw",
                "lens": "Movements",
                "reason": "x",
            }
        ]
        with patch("ai.pairing.pair_collections", return_value=picks):
            r = self._post(
                client, {"ratings": ratings, "answers": {"foreign": "Love them"}}
            )
        assert r.status_code == 200
        j = r.json()
        assert j["ok"] is True
        assert j["picks"][0]["name"] == "French New Wave"

    def test_pairing_failure_degrades_to_503(self, client):
        ratings = {str(i): 0.7 for i in range(1, 11)}
        with patch("ai.pairing.pair_collections", side_effect=PairingError("no key")):
            r = self._post(client, {"ratings": ratings, "answers": {}})
        assert r.status_code == 503
        assert r.json()["error"] == "pairing_failed"

    def test_throttled_after_the_window_cap(self, client):
        ratings = {str(i): 0.7 for i in range(1, 11)}
        with patch(
            "ai.pairing.pair_collections",
            return_value=[{"name": "A", "slug": "a", "lens": "L", "reason": ""}],
        ):
            codes = [
                self._post(client, {"ratings": ratings, "answers": {}}).status_code
                for _ in range(7)
            ]
        assert codes[:6] == [200] * 6  # first six allowed
        assert codes[6] == 429  # seventh throttled (cap is 6/window)


@pytest.mark.django_db
class TestPairParsing:
    def test_parse_resolves_names_dedups_and_limits(self):
        lens = LensFactory(slug="movements", name="Movements")
        a = CollectionFactory(lens=lens, name="French New Wave")
        b = CollectionFactory(lens=lens, name="Mumblecore")
        cols = [a, b]
        text = (
            'here you go: {"picks":['
            '{"collection":"french new wave","reason":"case-insensitive match"},'
            '{"collection":"French New Wave","reason":"dup, skipped"},'
            '{"collection":"Does Not Exist","reason":"skipped"},'
            '{"collection":"Mumblecore","reason":"second"}]}'
        )
        picks = _parse_picks(text, cols, limit=2)
        assert [p["name"] for p in picks] == ["French New Wave", "Mumblecore"]
        assert picks[0]["slug"] == a.slug
        assert picks[0]["lens"] == "Movements"

    def test_parse_garbage_returns_empty(self):
        assert _parse_picks("no json here", [], 2) == []


@pytest.mark.django_db
class TestPairService:
    def _wire_llm_key(self):
        from ai.models import LLM

        llm = LLM.objects.get(platform="anthropic")
        llm.api_key = "sk-test"
        llm.save()
        return llm

    def test_happy_path(self, settings):
        settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
        self._wire_llm_key()  # guest_pairing prompt seeded + wired to anthropic by migration
        lens = LensFactory(slug="movements", name="Movements")
        col = CollectionFactory(lens=lens, name="French New Wave")
        CollectionFactory(lens=lens, name="Mumblecore")
        f1 = FilmFactory(title="Breathless")
        f2 = FilmFactory(title="Persona")
        ratings = {str(f1.id): 0.9, str(f2.id): 0.8}
        reply = (
            '{"picks":[{"collection":"French New Wave","reason":"You adored Breathless."}]}',
            {},
        )
        with patch("ai.pairing.call_and_log", return_value=reply) as m:
            picks = pair_collections(ratings, {"foreign": "Love them"}, limit=2)
        assert m.called
        assert len(picks) == 1
        assert picks[0]["name"] == "French New Wave"
        assert picks[0]["slug"] == col.slug
        assert "Breathless" in picks[0]["reason"]

    def test_no_api_key_raises(self):
        # anthropic LLM seeded with a blank key → PairingError, no LLM call
        CollectionFactory(lens=LensFactory(slug="lists", name="Lists"))
        f = FilmFactory()
        with patch("ai.pairing.call_and_log") as m, pytest.raises(PairingError):
            pair_collections({str(f.id): 0.8}, {}, limit=2)
        assert not m.called
