"""Goals on accept (accounts.goal_suggestions + /goals/suggest/): two close
suggestions, one stretch and the film to watch next, accepted through the
ordinary goal toggle."""

import json
from datetime import date, timedelta

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from accounts import goal_suggestions as gs
from accounts.models import Goal, UserFilm
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
    UserFactory,
)
from tracking.models import TrackerEvent


@pytest.fixture(autouse=True)
def _clean_cache(settings):
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    }
    cache.clear()


@pytest.fixture
def no_model(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("the model must not be called here")

    monkeypatch.setattr("ai.pairing.recommend_goal_for_user", refuse)


def lens(slug):
    return LensFactory(slug=slug, name=slug.title())


def coll(n_films, *, lens_slug="movements", year=1960, **kw):
    c = CollectionFactory(lens=lens(lens_slug), **kw)
    films = [
        CollectionFilmFactory(
            collection=c, film=FilmFactory(release_date=date(year + i, 1, 1))
        ).film
        for i in range(n_films)
    ]
    return c, films


def saw(user, films, rating=None):
    for f in films:
        UserFilm.objects.create(user=user, film=f, rating=rating)


@pytest.mark.django_db
class TestCloseSuggestions:
    def test_fewest_left_then_best_rated_and_never_too_far_or_untouched(self, no_model):
        user = UserFactory()
        two_left, f1 = coll(5)
        one_left, f2 = coll(4, lens_slug="auteurs")
        loved, f3 = coll(5, lens_slug="lists")
        far, f4 = coll(12)
        untouched, _ = coll(3)
        saw(user, f1[:3], 0.5)
        saw(user, f2[:3], 0.5)
        saw(user, f3[:3], 0.9)
        saw(user, f4[:1])
        idx = gs.get_canon_index()
        seen, ratings, goals = gs._member_state(user)
        ranked = gs.close_candidates(idx, seen, ratings, goals)
        assert ranked == [one_left.pk, loved.pk, two_left.pk]
        assert far.pk not in ranked and untouched.pk not in ranked

    def test_a_goal_and_the_broad_lists_are_never_suggested(self, no_model):
        user = UserFactory()
        mine, f1 = coll(3)
        _spine, f2 = coll(3, slug="the-greatest-films-of-all-time")
        saw(user, f1[:1] + f2[:1])
        Goal.objects.create(user=user, collection=mine, slot=1)
        idx = gs.get_canon_index()
        seen, ratings, goals = gs._member_state(user)
        assert gs.close_candidates(idx, seen, ratings, goals) == []

    def test_the_second_comes_from_another_lens_when_it_can(self):
        idx = {"coll_lens": {1: "movements", 2: "movements", 3: "auteurs"}}
        assert gs._lens_spread([1, 2, 3], idx) == [1, 3, 2]
        assert gs._lens_spread([1, 2], idx) == [1, 2]


@pytest.mark.django_db
class TestTheStretch:
    def test_the_stretch_waits_for_the_model_and_keeps_its_markup(self, monkeypatch):
        user = UserFactory()
        close, f1 = coll(3)
        barely, f2 = coll(12, lens_slug="auteurs")  # 11 left: too far to be close
        fresh, _ = coll(6, lens_slug="lists")
        saw(user, f1[:2], 0.8)
        saw(user, f2[:1], 0.8)
        asked = {}
        reason = "You rated <b>Ghost World</b> highly &#x27;90s"

        def model(u, pool=None):
            asked["pool"] = pool
            return {"id": barely.pk, "reason": reason}

        monkeypatch.setattr("ai.pairing.recommend_goal_for_user", model)
        offered = gs.offer(user)
        # The close card and the film come at once; the stretch card waits.
        assert offered["cards"][0]["id"] == close.pk and offered["film"]
        assert offered["cards"][1] == {"kind": "stretch", "pending": True}
        assert "pool" not in asked
        card = gs.stretch_pick(user, exclude=[close.pk])
        assert (card["id"], card["reason"]) == (barely.pk, reason)
        assert close.pk not in asked["pool"] and fresh.pk in asked["pool"]
        user.refresh_from_db()
        assert user.last_ai_use_at is not None  # the model's answer spent a use
        # Asked once: shown again, the pick is there at once.
        again = gs.offer(user)["cards"]
        assert not any(c.get("pending") for c in again)
        assert barely.pk in [c["id"] for c in again]

    def test_without_the_model_the_most_valuable_unstarted_one(self, no_model):
        user = UserFactory(last_ai_use_at=timezone.now())  # allowance spent
        _small, _ = coll(2)
        big, _ = coll(9)
        started, f = coll(12)  # one seen, 11 left: a stretch, not close
        saw(user, f[:1])
        idx = gs.get_canon_index()
        seen, _r, goals = gs._member_state(user)
        order = gs.stretch_fallback(idx, seen, goals)
        assert order[0] == big.pk and order[-1] == started.pk
        cards = gs.offer(user)["cards"]
        assert cards[0]["kind"] == "stretch" and cards[0]["reason"] == ""

    def test_a_pick_the_model_did_not_make_prints_no_filler(self, monkeypatch):
        user = UserFactory()
        c, f = coll(12)
        saw(user, f[:1], 0.7)
        monkeypatch.setattr(
            "ai.pairing.recommend_goal_for_user",
            lambda u, pool=None: {
                "id": c.pk,
                "reason": "A strong fit.",
                "padded": True,
            },
        )
        gs.offer(user)
        assert gs.stretch_pick(user)["reason"] == ""

    def test_a_model_failure_falls_back(self, monkeypatch):
        user = UserFactory()
        c, f = coll(12)
        saw(user, f[:1], 0.7)

        def broken(*a, **k):
            raise RuntimeError("provider down")

        monkeypatch.setattr("ai.pairing.recommend_goal_for_user", broken)
        assert gs.offer(user)["cards"][0].get("pending")
        card = gs.stretch_pick(user)
        assert card["id"] == c.pk and card["reason"] == ""
        user.refresh_from_db()
        assert user.last_ai_use_at is None  # nothing answered, nothing spent


@pytest.mark.django_db
class TestTheOffer:
    def test_as_many_cards_as_free_slots(self, no_model):
        user = UserFactory(last_ai_use_at=timezone.now())
        _a, fa = coll(3)
        _b, fb = coll(3, lens_slug="auteurs")
        coll(5, lens_slug="lists")
        coll(5)
        saw(user, fa[:1] + fb[:1])
        assert len(gs.offer(user)["cards"]) == 3
        cache.clear()
        Goal.objects.create(user=user, collection=coll(2)[0], slot=1)
        Goal.objects.create(user=user, collection=coll(2)[0], slot=2)
        assert len(gs.offer(user)["cards"]) == 1
        Goal.objects.create(user=user, collection=coll(2)[0], slot=3)
        assert gs.offer(user) == {"cards": [], "film": None}

    def test_watch_this_next_is_the_most_valuable_unseen_film_oldest_first(
        self, no_model
    ):
        user = UserFactory(last_ai_use_at=timezone.now())
        c, films = coll(4, year=1970)
        other, _ = coll(1)
        CollectionFilmFactory(collection=other, film=films[3])  # in two: worth more
        saw(user, films[:1])
        film = gs.offer(user)["film"]
        assert film["id"] == films[3].pk
        assert film["guide_url"] == f"/f/{films[3].tmdb_id}/"
        assert film["watch_url"].endswith(f"/movie/{films[3].tmdb_id}/watch")
        idx = gs.get_canon_index()
        seen = {films[0].pk, films[3].pk}
        assert gs.next_film(c.pk, idx, seen)["id"] == films[1].pk  # tie: oldest

    def test_showing_it_again_offers_the_same_goals(self, no_model):
        user = UserFactory(last_ai_use_at=timezone.now())
        for _ in range(2):
            saw(user, coll(3)[1][:1])
        first = [c["id"] for c in gs.offer(user)["cards"]]
        assert first and [c["id"] for c in gs.offer(user)["cards"]] == first

    def test_swap_walks_the_same_kind_and_says_when_it_runs_out(self, no_model):
        user = UserFactory(last_ai_use_at=timezone.now())
        firsts = []
        for i in range(4):
            c, f = coll(3, lens_slug=("movements", "auteurs", "lists", "movements")[i])
            saw(user, f[:1])
            firsts.append(c)
        cards = gs.offer(user)["cards"]
        close_ids = [c["id"] for c in cards if c["kind"] == "close"]
        found = gs.swap(user, "close", close_ids[0])
        assert found["card"]["kind"] == "close"
        assert found["card"]["id"] not in close_ids
        assert found["film"] is not None
        assert gs.swap(user, "close", found["card"]["id"]) is None


@pytest.mark.django_db
class TestWatchNext:
    def test_the_most_valuable_unseen_film_across_the_goals(self, no_model):
        user = UserFactory()
        a, fa = coll(3, year=1950)
        b, fb = coll(3, year=1980)
        CollectionFilmFactory(collection=coll(1)[0], film=fb[2])  # in two: worth more
        Goal.objects.create(user=user, collection=a, slot=1)
        Goal.objects.create(user=user, collection=b, slot=2)
        film = gs.watch_next(user)
        assert (film["id"], film["goal"]) == (fb[2].pk, b.name)
        saw(user, [fb[2]])
        assert gs.watch_next(user)["id"] == fa[0].pk  # then the oldest

    def test_none_without_goals(self):
        assert gs.watch_next(UserFactory()) is None

    def test_the_goals_box_shows_it_and_the_toggle_returns_it(self, client, no_model):
        user = UserFactory(goals_enabled=True)
        client.force_login(user)
        c, films = coll(2)
        page = client.get(f"/{user.profile_slug}/").content.decode()
        assert "data-watch-next hidden" in page
        j = client.post(reverse("toggle_goal", args=[c.pk])).json()
        assert j["watch_next"]["tmdb_id"] == films[0].tmdb_id
        page = client.get(f"/{user.profile_slug}/").content.decode()
        box = page.split("data-watch-next")[1].split("</div>\n</div>")[0]
        assert films[0].title in box and f"/f/{films[0].tmdb_id}/" in box


@pytest.mark.django_db
class TestTheEndpoints:
    def test_members_only(self, client):
        assert client.get(reverse("goal_suggest")).status_code == 302

    def test_suggest_and_swap(self, client, no_model):
        user = UserFactory(last_ai_use_at=timezone.now())
        client.force_login(user)
        for _i in range(3):
            saw(user, coll(3)[1][:1])
        body = client.get(reverse("goal_suggest")).json()
        assert body["ok"] and len(body["cards"]) == 3
        # The figures the score line opens with after an import or a sync.
        assert body["standing"]["canon_films"] == 3 and body["standing"]["score"]
        first = body["cards"][0]
        r = client.post(
            reverse("goal_suggest_swap"),
            json.dumps({"kind": first["kind"], "replace": first["id"]}),
            content_type="application/json",
        )
        assert r.status_code == 200 and "ok" in r.json()
        stretch = client.get(reverse("goal_suggest_stretch"), {"exclude": "1,x,2"})
        assert stretch.status_code == 200 and "ok" in stretch.json()
        bad = client.post(
            reverse("goal_suggest_swap"),
            json.dumps({"kind": "anything", "replace": 1}),
            content_type="application/json",
        )
        assert bad.status_code == 400

    def test_accepting_is_the_goal_toggle_and_is_tracked(self, client):
        user = UserFactory()
        client.force_login(user)
        c, _ = coll(3)
        client.post(reverse("toggle_goal", args=[c.pk]))
        ev = TrackerEvent.objects.get(user=user, source="goal_set")
        assert ev.subject_id == c.pk and c.name in ev.message
        client.post(reverse("toggle_goal", args=[c.pk]))
        assert not TrackerEvent.objects.filter(user=user, source="goal_set").exists()


@pytest.mark.django_db
class TestWhereItShows:
    def test_the_goals_box_carries_it_while_a_slot_is_free(self, client):
        user = UserFactory(goals_enabled=True)
        client.force_login(user)
        page = client.get(f"/{user.profile_slug}/").content.decode()
        assert "data-goal-offer-inline>" in page and "data-gof-modal" in page
        for i in range(3):
            Goal.objects.create(user=user, collection=coll(1)[0], slot=i + 1)
        page = client.get(f"/{user.profile_slug}/").content.decode()
        # Hidden while every slot is taken, ready to come back when one frees.
        assert "data-goal-offer-inline hidden>" in page
        assert "cb:goals-change" in page
        assert "data-gof-modal" in page  # still there to open the Goals box after

    def test_a_visitor_never_gets_it(self, client):
        member = UserFactory()
        page = client.get(f"/{member.profile_slug}/").content.decode()
        assert "data-gof-modal" not in page

    def test_settings_carries_the_modal_and_the_first_sync_asks_for_it(self, client):
        client.force_login(UserFactory(goals_enabled=True))
        page = client.get(reverse("account_settings")).content.decode()
        assert "data-gof-modal" in page
        assert "sessionStorage.setItem('cb_goal_offer', 'first-sync')" in page
        assert "sessionStorage.setItem('cb_goal_offer', 'import')" in page

    def test_the_wizard_asks_for_it_when_it_is_done(self, client):
        page = client.get("/onboarding/").content.decode()
        assert "sessionStorage.setItem('cb_goal_offer', 'wizard')" in page

    def test_the_events_are_counted(self, client):
        client.force_login(UserFactory(goals_enabled=True))
        page = client.get(reverse("account_settings")).content.decode()
        for name in (
            "goal_offer_shown",
            "goal_accepted",
            "goal_swapped",
            "goal_accept_all",
        ):
            assert name in page


def test_stretch_is_barely_begun_by_definition():
    assert gs.STRETCH_MAX_SEEN == 2 and gs.CLOSE_MAX_LEFT == 8
    assert timedelta(seconds=gs.CACHE_SECONDS) == timedelta(hours=1)
