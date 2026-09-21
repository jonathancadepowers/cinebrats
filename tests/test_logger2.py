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
    def test_renders_for_member(self, member_client):
        body = member_client.get("/logger/").content.decode()
        assert body.count("</html>")  # rendered
        assert "data-l2-grid" in body  # the rating grid
        # regression: no leaked Django comment (a multi-line {# #} renders as
        # literal text — must stay single-line)
        assert "{#" not in body

    def test_defaults_to_the_spine_with_filter_and_refresh(self, member_client):
        """The pool starts on the spine — the list a member is likeliest to have
        seen films from. Shown as the dropdown's own label AND as the selected
        menu option, so the control and the pool agree."""
        col = CollectionFactory(name="Greatest 250 Films of All Time")
        body = member_client.get("/logger/").content.decode()
        assert "data-lg-filter" in body  # the custom "Show films from" dropdown
        assert "data-l2-refresh" in body  # the swap-all-10 refresh button
        assert f"data-dd-label>{col.name}</span>" in body
        assert f'aria-selected="true" data-dd-opt="{col.id}"' in body

    def test_the_default_falls_back_to_whatever_is_flagged_the_spine(
        self, member_client
    ):
        """Matching on the title alone would silently drop the default to "All
        films" if the spine were ever renamed."""
        col = CollectionFactory(name="A Differently Named Spine", is_spine=True)
        body = member_client.get("/logger/").content.decode()
        assert f"data-dd-label>{col.name}</span>" in body

    def test_logger2_redirects_to_logger(self, client):
        r = client.get("/logger2/")
        assert r.status_code == 301
        assert r["Location"] == "/logger/"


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

    def test_falls_back_when_model_returns_nothing_usable(self, settings):
        # Transient/garbage model output must not error the viewer: fall back to the
        # highest-value collections so they always get recommendations.
        settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
        self._wire_llm_key()
        lens = LensFactory(slug="movements", name="Movements")
        for name in ("French New Wave", "Mumblecore", "New Hollywood"):
            CollectionFactory(lens=lens, name=name)
        f = FilmFactory(title="Breathless")
        reply = ("not json at all — no usable picks", {})  # unparseable
        with patch("ai.pairing.call_and_log", return_value=reply):
            picks = pair_collections({str(f.id): 0.9}, {}, limit=3)
        assert len(picks) == 3  # padded from top-value collections, no error
        assert len({p["slug"] for p in picks}) == 3

    def test_still_errors_when_there_are_no_collections(self, settings):
        # Fall-fall-back: genuinely nothing to recommend → PairingError (→ "try again")
        settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
        self._wire_llm_key()
        LensFactory(slug="movements", name="Movements")  # a lens, but no collections
        f = FilmFactory(title="Breathless")
        reply = ("garbage", {})
        with (
            patch("ai.pairing.call_and_log", return_value=reply),
            pytest.raises(PairingError),
        ):
            pair_collections({str(f.id): 0.9}, {}, limit=3)

    def test_no_api_key_raises(self):
        # anthropic LLM seeded with a blank key → PairingError, no LLM call
        CollectionFactory(lens=LensFactory(slug="lists", name="Lists"))
        f = FilmFactory()
        with patch("ai.pairing.call_and_log") as m, pytest.raises(PairingError):
            pair_collections({str(f.id): 0.8}, {}, limit=2)
        assert not m.called

    def test_never_pairs_an_auteur_whose_film_was_rated(self, settings):
        # Rating ANY film that belongs to an Auteur collection means the viewer
        # knows that director's work — so it's a stale pairing and is filtered from
        # the pool before the model sees it. Membership-based (not name-matching),
        # so a directing DUO works: the collection "Joel and Ethan Coen" is pruned
        # from a rated "No Country for Old Men" whose director field is the split
        # "Joel Coen, Ethan Coen" (the prod bug that name-matching missed).
        settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
        self._wire_llm_key()
        auteurs = LensFactory(slug="auteurs", name="Auteurs")
        coen = CollectionFactory(lens=auteurs, name="Joel and Ethan Coen")
        rated = FilmFactory(
            title="No Country for Old Men", director="Joel Coen, Ethan Coen"
        )
        CollectionFilmFactory(collection=coen, film=rated)
        movements = LensFactory(slug="movements", name="Movements")
        fnw = CollectionFactory(lens=movements, name="French New Wave")
        reply = ('{"picks":[{"collection":"French New Wave","reason":"x"}]}', {})
        with patch("ai.pairing.call_and_log", return_value=reply) as m:
            picks = pair_collections({str(rated.id): 0.95}, {}, limit=1)
        prompt_text = m.call_args[0][2]  # the Coen auteur never reaches the model
        assert "Joel and Ethan Coen" not in prompt_text
        assert "French New Wave" in prompt_text
        assert picks and picks[0]["slug"] == fnw.slug
        assert all(p["slug"] != coen.slug for p in picks)

    def test_focus_restricts_pool_to_requested_lens(self, settings):
        # The pool is heavily Auteur-tilted, so a chosen Collection type must RESTRICT
        # the candidate pool to that Lens — otherwise auteurs drown the results.
        settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
        self._wire_llm_key()
        movements = LensFactory(slug="movements", name="Movements")
        auteurs = LensFactory(slug="auteurs", name="Auteurs")
        for n in ("French New Wave", "Mumblecore", "New Hollywood"):
            CollectionFactory(lens=movements, name=n)
        for n in ("Kubrick", "Kurosawa", "Varda"):
            CollectionFactory(lens=auteurs, name=n)
        f = FilmFactory(title="Breathless")
        reply = ('{"picks":[{"collection":"French New Wave","reason":"x"}]}', {})
        with patch("ai.pairing.call_and_log", return_value=reply) as m:
            picks = pair_collections(
                {str(f.id): 0.9}, {"focus": ["Important film Movements"]}, limit=3
            )
        prompt = m.call_args[0][2]
        assert "French New Wave" in prompt  # the requested lens is in the pool
        assert "Kubrick" not in prompt  # auteurs excluded from the pool entirely
        assert "VIEWER PREFERENCES" in prompt  # the honor directive (all three prefs)
        assert all(p["lens"] == "Movements" for p in picks)  # results all match

    def test_seen_film_ids_excludes_mostly_seen_collections(self, settings):
        # pair_collections's own ratings dict is only ever a handful of films
        # (e.g. onboarding's Top Ten) — seen_film_ids lets a caller fold in a
        # much bigger already-seen history (e.g. an imported Letterboxd
        # library) so a mostly-finished Collection is still excluded even
        # though none of those extra films were "rated" in this call.
        settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
        self._wire_llm_key()
        lens = LensFactory(slug="movements", name="Movements")
        seen_col = CollectionFactory(lens=lens, name="Already Seen")
        fresh_col = CollectionFactory(lens=lens, name="Fresh One")
        seen_films = [FilmFactory() for _ in range(2)]
        for f in seen_films:
            CollectionFilmFactory(collection=seen_col, film=f)
        for _ in range(2):
            CollectionFilmFactory(collection=fresh_col, film=FilmFactory())
        rated = FilmFactory()
        reply = ('{"picks":[{"collection":"Fresh One","reason":"y"}]}', {})
        with patch("ai.pairing.call_and_log", return_value=reply) as m:
            picks = pair_collections(
                {str(rated.id): 1.0},
                {},
                limit=1,
                seen_film_ids={f.id for f in seen_films},
            )
        prompt_text = m.call_args[0][2]
        assert "Already Seen" not in prompt_text
        assert "Fresh One" in prompt_text
        assert picks and picks[0]["name"] == "Fresh One"

    def test_without_seen_film_ids_mostly_seen_collection_still_offered(self, settings):
        # Sanity check for the test above: WITHOUT seen_film_ids, the same
        # already-finished collection is not excluded (its films were never
        # part of `ratings`), confirming the exclusion above is driven by the
        # new parameter and not some other rule.
        settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
        self._wire_llm_key()
        lens = LensFactory(slug="movements", name="Movements")
        seen_col = CollectionFactory(lens=lens, name="Already Seen")
        for _ in range(2):
            CollectionFilmFactory(collection=seen_col, film=FilmFactory())
        rated = FilmFactory()
        reply = ('{"picks":[{"collection":"Already Seen","reason":"y"}]}', {})
        with patch("ai.pairing.call_and_log", return_value=reply) as m:
            pair_collections({str(rated.id): 1.0}, {}, limit=1)
        prompt_text = m.call_args[0][2]
        assert "Already Seen" in prompt_text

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
