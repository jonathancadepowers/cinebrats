"""/logger — the taste→Collection pairing front door. Covers the
page render, the public pairing endpoint (validation / success / failure /
throttle), and the pairing service itself (LLM mocked)."""

from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet

from ai.pairing import (
    _EXCLUDED_REC_SLUGS as EXCLUDED,
)
from ai.pairing import (
    PairingError,
    _parse_picks,
    pair_collections,
    recommend_goal_for_user,
)
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
    UserFactory,
    UserFilmFactory,
)


@pytest.mark.django_db
class TestLoggerPage:
    def test_renders_for_guest_with_pairing_ui(self, client):
        body = client.get("/logger/").content.decode()
        assert body.count("</html>")  # rendered
        assert "deep corners of essential cinema" in body  # the value prop
        assert "data-l2-modal" in body  # the pairing modal
        assert "data-l2-prog" in body  # the progress bar
        assert "/logger/pair/" in body  # wired to the endpoint
        # regression: no leaked Django comment (a multi-line {# #} renders as
        # literal text — must stay single-line)
        assert "{#" not in body
        # the persistent guest toast is suppressed here (the hero does that job)
        assert "data-guest-toast" not in body

    def test_pairing_is_the_front_door(self, client):
        # the pairing onboarding is now BOTH the homepage / and /logger/
        for path in ("/", "/logger/"):
            body = client.get(path).content.decode()
            assert "data-l2-modal" in body
            assert "deep corners of essential cinema" in body

    def test_defaults_to_21st_century_with_filter_and_refresh(self, client):
        col = CollectionFactory(name="Greatest Films of the 21st Century")
        body = client.get("/logger/").content.decode()
        assert "data-lg-filter" in body  # the custom "Show films from" dropdown
        assert "data-l2-refresh" in body  # the swap-all-10 refresh button
        # the 21st-century list is the pre-selected default (always):
        # shown as the dropdown's current label + the selected menu option
        assert f"data-dd-label>{col.name}</span>" in body
        assert f'aria-selected="true" data-dd-opt="{col.id}"' in body

    def test_logger2_redirects_to_logger(self, client):
        r = client.get("/logger2/")
        assert r.status_code == 301
        assert r["Location"] == "/logger/"


@pytest.mark.django_db
class TestLogger2PairEndpoint:
    URL = "/logger/pair/"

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

    def test_parse_tolerates_name_key_bracketed_lens_and_bare_array(self):
        lens = LensFactory(slug="movements", name="Movements")
        a = CollectionFactory(lens=lens, name="French New Wave")
        b = CollectionFactory(lens=lens, name="Elevated Horror")
        # a bare [...] array, a "name" key instead of "collection", and a trailing
        # "[Lens]" annotation the model sometimes echoes back — all must resolve
        text = (
            '[{"name":"French New Wave","reason":"a"},'
            '{"name":"Elevated Horror [Movements]","why":"b"}]'
        )
        picks = _parse_picks(text, [a, b], limit=2)
        assert [p["name"] for p in picks] == ["French New Wave", "Elevated Horror"]
        assert picks[1]["reason"] == "b"  # falls back to the "why" key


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
        self._wire_llm_key()  # collection_pairing prompt seeded + wired to anthropic by migration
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
        # the model returned one usable pick; the service pads to exactly `limit`
        assert len(picks) == 2
        assert picks[0]["name"] == "French New Wave"  # the real pick comes first
        assert picks[0]["slug"] == col.slug
        assert "Breathless" in picks[0]["reason"]
        # every pick carries the film count + points-to-finish figures
        assert "films" in picks[0] and "points" in picks[0]

    def test_pads_to_limit_when_model_returns_too_few(self, settings):
        settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
        self._wire_llm_key()
        lens = LensFactory(slug="movements", name="Movements")
        for name in ("French New Wave", "Mumblecore", "New Hollywood", "Dogme 95"):
            CollectionFactory(lens=lens, name=name)
        f = FilmFactory(title="Breathless")
        # model returns a single pick, but we always want three
        reply = ('{"picks":[{"collection":"French New Wave","reason":"x"}]}', {})
        with patch("ai.pairing.call_and_log", return_value=reply):
            picks = pair_collections({str(f.id): 0.9}, {}, limit=3)
        assert len(picks) == 3
        assert picks[0]["name"] == "French New Wave"
        assert len({p["slug"] for p in picks}) == 3  # distinct

    def test_no_api_key_raises(self):
        # anthropic LLM seeded with a blank key → PairingError, no LLM call
        CollectionFactory(lens=LensFactory(slug="lists", name="Lists"))
        f = FilmFactory()
        with patch("ai.pairing.call_and_log") as m, pytest.raises(PairingError):
            pair_collections({str(f.id): 0.8}, {}, limit=2)
        assert not m.called

    def test_never_pairs_the_broad_greatest_lists(self, settings):
        # The spine + its best-of-all-time companion Lists are never surfaced as
        # pairings — filtered from the pool before the model sees them.
        settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
        self._wire_llm_key()
        lists = LensFactory(slug="lists", name="Lists")
        CollectionFactory(
            lens=lists,
            name="Greatest 250 Films of All Time",
            slug="the-greatest-films-of-all-time",
        )
        CollectionFactory(
            lens=lists,
            name="Beyond 250: The Rest of the Greatest Films of All-Time",
            slug="beyond-250-the-rest-of-the-greatest-films-of-all-t",
        )
        fnw = CollectionFactory(
            lens=LensFactory(slug="movements", name="Movements"), name="French New Wave"
        )
        f = FilmFactory(title="Breathless")
        reply = ('{"picks":[{"collection":"French New Wave","reason":"x"}]}', {})
        with patch("ai.pairing.call_and_log", return_value=reply) as m:
            picks = pair_collections({str(f.id): 0.9}, {}, limit=1)
        prompt_text = m.call_args[0][2]  # the excluded Lists never reach the model
        assert "Greatest 250 Films of All Time" not in prompt_text
        assert "Beyond 250" not in prompt_text
        assert "French New Wave" in prompt_text
        assert picks and picks[0]["slug"] == fnw.slug
        assert all(p["slug"] not in EXCLUDED for p in picks)


@pytest.mark.django_db
class TestRecommendGoalForUser:
    def test_excludes_mostly_seen_collections(self, settings):
        settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
        from ai.models import LLM
        from scoring.models import CanonVersion

        llm = LLM.objects.get(platform="anthropic")
        llm.api_key = "sk-test"
        llm.save()
        lens = LensFactory(slug="movements", name="Movements")
        seen_col = CollectionFactory(lens=lens, name="Already Seen")
        fresh_col = CollectionFactory(lens=lens, name="Fresh One")
        user = UserFactory()
        # seen_col: 2 films, both seen (100% ≥ cap) → filtered out;
        # fresh_col: 2 films, none seen → eligible.
        for _ in range(2):
            f = FilmFactory()
            CollectionFilmFactory(collection=seen_col, film=f)
            UserFilmFactory(user=user, film=f, rating=0.8)
        for _ in range(2):
            CollectionFilmFactory(collection=fresh_col, film=FilmFactory())
        CanonVersion.bump()
        reply = ('{"picks":[{"collection":"Fresh One","reason":"y"}]}', {})
        with patch("ai.pairing.call_and_log", return_value=reply) as m:
            pick = recommend_goal_for_user(user)
        # the mostly-seen collection never reached the model's catalog
        prompt_text = m.call_args[0][2]
        assert "Already Seen" not in prompt_text
        assert "Fresh One" in prompt_text
        assert pick["name"] == "Fresh One"

    def test_never_recommends_the_broad_greatest_lists(self, settings):
        # The spine + companion best-of Lists are never recommended as a goal, even
        # when they have unseen films (i.e. not filtered by the seen-fraction cap).
        settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
        from ai.models import LLM
        from scoring.models import CanonVersion

        llm = LLM.objects.get(platform="anthropic")
        llm.api_key = "sk-test"
        llm.save()
        lists = LensFactory(slug="lists", name="Lists")
        spine = CollectionFactory(
            lens=lists,
            name="Greatest 250 Films of All Time",
            slug="the-greatest-films-of-all-time",
        )
        fresh = CollectionFactory(
            lens=LensFactory(slug="movements", name="Movements"), name="Fresh One"
        )
        user = UserFactory()
        for _ in range(2):  # both collections wholly unseen (survive the seen cap)
            CollectionFilmFactory(collection=spine, film=FilmFactory())
            CollectionFilmFactory(collection=fresh, film=FilmFactory())
        UserFilmFactory(user=user, film=FilmFactory(), rating=0.8)  # give them a taste
        CanonVersion.bump()
        reply = ('{"picks":[{"collection":"Fresh One","reason":"y"}]}', {})
        with patch("ai.pairing.call_and_log", return_value=reply) as m:
            pick = recommend_goal_for_user(user)
        prompt_text = m.call_args[0][2]
        assert "Greatest 250 Films of All Time" not in prompt_text  # excluded
        assert "Fresh One" in prompt_text
        assert pick["name"] == "Fresh One"


@pytest.mark.django_db
class TestRecommendGoalEndpoint:
    URL = "/canon/recommend-goal/"

    def test_requires_login(self, client):
        assert client.post(self.URL).status_code in (302, 403)

    def test_rate_limited_returns_429(self, client):
        from django.utils import timezone

        u = UserFactory(last_ai_use_at=timezone.now())
        client.force_login(u)
        r = client.post(self.URL)
        assert r.status_code == 429
        assert r.json()["error"] == "rate_limited"

    def test_success_sets_goal_and_stamps_use(self, client):
        from accounts.models import Goal

        lens = LensFactory(slug="movements", name="Movements")
        col = CollectionFactory(lens=lens, name="French New Wave")
        u = UserFactory()
        client.force_login(u)
        pick = {
            "id": col.id,
            "name": col.name,
            "slug": col.slug,
            "lens": "Movements",
            "reason": "x",
            "films": 5,
            "points": "9.00",
        }
        with patch("ai.pairing.recommend_goal_for_user", return_value=pick):
            r = client.post(self.URL)
        assert r.status_code == 200
        assert r.json()["pick"]["name"] == "French New Wave"
        assert Goal.objects.filter(user=u, collection=col).exists()
        u.refresh_from_db()
        assert u.last_ai_use_at is not None
