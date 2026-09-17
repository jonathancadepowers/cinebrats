import pytest
from django.core.cache import cache

from accounts.models import TasteAnswer, TasteQuestion
from catalog.views import apply_guest_import
from tests.factories import (
    CollectionFilmFactory,
    FilmFactory,
    UserFactory,
    UserFilmFactory,
)


@pytest.mark.django_db
def test_anon_can_load_onboarding(client):
    resp = client.get("/onboarding/")
    assert resp.status_code == 200
    body = resp.content.decode()
    assert (
        "Your answers below are used to construct your public CineBrats profile" in body
    )
    assert "Give us your all-time Top Ten films." in body


@pytest.mark.django_db
def test_authed_can_load_onboarding(client):
    user = UserFactory()
    client.force_login(user)
    resp = client.get("/onboarding/")
    assert resp.status_code == 200


@pytest.mark.django_db
def test_movie_search_is_public(client, monkeypatch):
    monkeypatch.setattr(
        "accounts.onboarding.search_movie",
        lambda q: [{"id": 1, "title": "Test Film", "release_date": "2000-01-01"}],
    )
    resp = client.get("/onboarding/search/movies/?q=te")
    assert resp.status_code == 200
    assert resp.json()["results"][0]["title"] == "Test Film"


@pytest.mark.django_db
def test_person_search_is_public(client, monkeypatch):
    monkeypatch.setattr(
        "accounts.onboarding.search_person",
        lambda q: [{"id": 2, "name": "Test Director"}],
    )
    resp = client.get("/onboarding/search/people/?q=te")
    assert resp.status_code == 200
    assert resp.json()["results"][0]["name"] == "Test Director"


@pytest.mark.django_db
def test_pair_endpoint_requires_ten_films(client):
    resp = client.post(
        "/onboarding/pair/",
        data='{"topten": [1,2,3], "answers": {}}',
        content_type="application/json",
    )
    assert resp.status_code == 400
    assert resp.json()["error"] == "need_more"


@pytest.mark.django_db
def test_pick_meta_requires_a_tmdb_id(client):
    resp = client.get("/onboarding/pick-meta/")
    assert resp.status_code == 400


@pytest.mark.django_db
def test_pick_meta_for_a_canon_film(client, monkeypatch):
    cache.clear()
    film = FilmFactory(tmdb_id=555)
    CollectionFilmFactory(film=film)
    monkeypatch.setattr(
        "accounts.onboarding.movie_basics",
        lambda tmdb_id: {"year": "1999", "director": "Some Director"},
    )
    resp = client.get("/onboarding/pick-meta/?tmdb_id=555")
    assert resp.status_code == 200
    j = resp.json()
    assert j["ok"] is True
    assert j["year"] == "1999"
    assert j["director"] == "Some Director"
    assert j["in_canon"] is True


@pytest.mark.django_db
def test_pick_meta_for_a_non_canon_film(client, monkeypatch):
    cache.clear()
    monkeypatch.setattr(
        "accounts.onboarding.movie_basics",
        lambda tmdb_id: {"year": "2001", "director": "Nobody"},
    )
    resp = client.get("/onboarding/pick-meta/?tmdb_id=999999")
    assert resp.status_code == 200
    assert resp.json()["in_canon"] is False


@pytest.mark.django_db
def test_pick_meta_returns_404_for_unresolvable_film(client, monkeypatch):
    monkeypatch.setattr("accounts.onboarding.movie_basics", lambda tmdb_id: None)
    resp = client.get("/onboarding/pick-meta/?tmdb_id=123")
    assert resp.status_code == 404


@pytest.mark.django_db
def test_pick_meta_for_a_director_lists_films(client, monkeypatch):
    monkeypatch.setattr(
        "accounts.onboarding._director_film_titles",
        lambda person_id: "Film A, Film B",
    )
    resp = client.get("/onboarding/pick-meta/?tmdb_id=42&type=director")
    assert resp.status_code == 200
    j = resp.json()
    assert j["ok"] is True
    assert j["films"] == "Film A, Film B"


@pytest.mark.django_db
def test_director_film_titles_caps_at_three_and_directing_only(monkeypatch):
    from accounts.onboarding import _director_film_titles

    cache.clear()
    crew = [
        {"job": "Director", "title": f"Directed {i}", "popularity": 10 - i}
        for i in range(8)
    ] + [{"job": "Writer", "title": "Written Only", "popularity": 999}]
    monkeypatch.setattr(
        "catalog.tmdb._get", lambda *a, **k: {"movie_credits": {"crew": crew}}
    )
    result = _director_film_titles(person_id=1)
    titles = result.split(", ")
    # Three, not five: that's what fits beside the portrait on a Taste card.
    assert len(titles) == 3
    assert "Written Only" not in titles
    assert titles == ["Directed 0", "Directed 1", "Directed 2"]


@pytest.mark.django_db
def test_pair_endpoint_resolves_films_and_returns_picks(client, monkeypatch):
    films = [FilmFactory() for _ in range(10)]
    by_tmdb = {i + 1: films[i] for i in range(10)}
    monkeypatch.setattr(
        "tracks.services.resolve_film", lambda tmdb_id: by_tmdb[tmdb_id]
    )
    monkeypatch.setattr(
        "ai.pairing.pair_collections_rich",
        lambda ratings, answers, limit=3, seen_film_ids=None: {
            "headline": "h",
            "summary": "s",
            "picks": [
                {"id": 1, "name": "Mumblecore", "lens": "Movements", "reason": "r"}
            ],
        },
    )
    resp = client.post(
        "/onboarding/pair/",
        data='{"topten": [1,2,3,4,5,6,7,8,9,10], "answers": {"foreign": "Some"}}',
        content_type="application/json",
    )
    assert resp.status_code == 200
    j = resp.json()
    assert j["ok"] is True
    assert j["picks"][0]["name"] == "Mumblecore"


@pytest.mark.django_db
def test_pair_endpoint_folds_in_full_watch_history_when_authenticated(
    client, monkeypatch
):
    # A signed-in visitor who imported their Letterboxd data in step 4 may
    # have hundreds of already-seen films beyond the 10 in their Top Ten —
    # those must reach the pairing call too, or a mostly-finished Collection
    # could still get recommended (see ai.pairing._prune_mostly_seen).
    user = UserFactory()
    client.force_login(user)
    already_seen = FilmFactory()
    UserFilmFactory(user=user, film=already_seen, rating=0.8)

    topten_films = [FilmFactory() for _ in range(10)]
    by_tmdb = {i + 1: topten_films[i] for i in range(10)}
    monkeypatch.setattr(
        "tracks.services.resolve_film", lambda tmdb_id: by_tmdb[tmdb_id]
    )
    captured = {}

    def fake_pair(ratings, answers, limit=3, seen_film_ids=None):
        captured["seen_film_ids"] = seen_film_ids
        return {"headline": "h", "summary": "s", "picks": []}

    monkeypatch.setattr("ai.pairing.pair_collections_rich", fake_pair)
    resp = client.post(
        "/onboarding/pair/",
        data='{"topten": [1,2,3,4,5,6,7,8,9,10], "answers": {}}',
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert already_seen.id in captured["seen_film_ids"]
    assert all(f.id in captured["seen_film_ids"] for f in topten_films)


@pytest.mark.django_db
class TestApplyGuestImportExtras:
    def test_taste_answers_are_written_only_when_none_exist(self):
        user = UserFactory()
        film_q = TasteQuestion.objects.create(question="Best film?", type="film")
        director_q = TasteQuestion.objects.create(
            question="Best director?", type="director"
        )
        # six more so a whole row of 6 is possible
        extra = [
            TasteQuestion.objects.create(question=f"Q{i}", type="film")
            for i in range(4)
        ]
        qids = [film_q.id, director_q.id] + [q.id for q in extra]
        taste_answers = {str(qids[i]): 100 + i for i in range(6)}

        apply_guest_import(
            user,
            films={},
            goals=[],
            paired=False,
            answers={},
            taste_answers=taste_answers,
        )
        assert TasteAnswer.objects.filter(user=user).count() == 6

        # A second call must not duplicate/overwrite existing answers.
        apply_guest_import(
            user,
            films={},
            goals=[],
            paired=False,
            answers={},
            taste_answers=taste_answers,
        )
        assert TasteAnswer.objects.filter(user=user).count() == 6

    def test_fav_films_all_or_nothing(self):
        user = UserFactory()
        apply_guest_import(
            user, films={}, goals=[], paired=False, answers={}, fav_films=[1, 2, 3]
        )
        user.refresh_from_db()
        assert user.fav_films == []  # partial list refused

        ten = list(range(101, 111))
        apply_guest_import(
            user, films={}, goals=[], paired=False, answers={}, fav_films=ten
        )
        user.refresh_from_db()
        assert user.fav_films == ten

    def test_profile_never_overwrites_existing_values(self):
        user = UserFactory(first_name="Original")
        apply_guest_import(
            user,
            films={},
            goals=[],
            paired=False,
            answers={},
            profile={"first_name": "New Name", "bio": "A bio", "avatar": "ghost"},
        )
        user.refresh_from_db()
        assert user.first_name == "Original"  # untouched — already set
        assert user.bio == "A bio"  # was blank, so this one is written
        assert user.avatar == "ghost"  # avatar always applies

    def test_profile_details_are_written_when_blank_and_valid(self):
        user = UserFactory(first_name="")
        apply_guest_import(
            user,
            films={},
            goals=[],
            paired=False,
            answers={},
            profile={
                "last_name": "Rivera",
                "birth_year": 1990,
                "country": "us",
                "region": "Texas",
                "twitter": "https://x.com/example",
                "letterboxd": "https://letterboxd.com/example",
                "website": "example.com",
            },
        )
        user.refresh_from_db()
        assert user.last_name == "Rivera"
        assert user.birth_year == 1990
        assert user.country == "US"
        assert user.region == "Texas"
        assert user.twitter_handle == "example"
        assert user.letterboxd_username == "example"
        assert user.website_url == "https://example.com"

    def test_profile_details_never_overwrite_existing_and_reject_invalid(self):
        user = UserFactory(
            last_name="Kept", country="GB", birth_year=1980, twitter_handle="kept"
        )
        apply_guest_import(
            user,
            films={},
            goals=[],
            paired=False,
            answers={},
            profile={
                "last_name": "New",
                "country": "US",
                "birth_year": 1990,
                "twitter": "new",
                "letterboxd": "not valid!!",
                "website": "not a url",
            },
        )
        user.refresh_from_db()
        assert user.last_name == "Kept"  # untouched — already set
        assert user.country == "GB"  # untouched — already set
        assert user.birth_year == 1980  # untouched — already set
        assert user.twitter_handle == "kept"  # untouched — already set
        assert user.letterboxd_username == ""  # invalid, silently skipped
        assert user.website_url == ""  # invalid, silently skipped
