"""Editing the Taste tab from the member's own page.

The owner of a page can change a Taste answer from a pencil on its card, and
edit the Top 10 and the Moments from a pencil beside each box's ⓘ. Each
modal saves through its own endpoint, which applies exactly the validation the
/settings form does and answers with the server-rendered markup the page swaps
in. A visitor — signed in or not — never sees the controls.
"""

from unittest.mock import patch

import pytest

from accounts.models import Moment, TasteAnswer, TasteQuestion
from tests.factories import UserFactory


def _basics(tmdb_id):
    return {
        "tmdb_id": tmdb_id,
        "title": f"Film {tmdb_id}",
        "overview": "",
        "year": 1990 + (tmdb_id % 30),
        "director": "Agnès Varda",
        "director_last": "Varda",
        "poster_url": f"https://image.tmdb.org/t/p/w342/{tmdb_id}.jpg",
        "tmdb_url": f"https://www.themoviedb.org/movie/{tmdb_id}",
    }


def _collage(person_id):
    return {"name": f"Director {person_id}", "posters": ["https://x/p1.jpg"]}


@pytest.fixture(autouse=True)
def fake_tmdb():
    """Hydration goes through these two helpers; faking them keeps the suite
    offline and makes the rendered titles predictable."""
    with (
        patch("accounts.views.movie_basics", side_effect=_basics),
        patch("accounts.views._director_collage", side_effect=_collage),
    ):
        yield


@pytest.fixture
def furnished(member):
    """A member with a full first row of Taste answers (five films and one
    director), a Top 10, and one Moment."""
    films = list(TasteQuestion.objects.filter(type=TasteQuestion.Type.FILM)[:5])
    director = TasteQuestion.objects.filter(type=TasteQuestion.Type.DIRECTOR).first()
    assert len(films) == 5 and director is not None, "expected the seeded questions"
    rows = [
        TasteAnswer(user=member, question=q, position=i, answer_tmdb_id=600 + i)
        for i, q in enumerate(films)
    ]
    rows.append(
        TasteAnswer(
            user=member, question=director, position=5, answer_person_tmdb_id=9001
        )
    )
    TasteAnswer.objects.bulk_create(rows)
    member.fav_films = list(range(101, 111))
    member.save(update_fields=["fav_films"])
    Moment.objects.create(
        user=member, position=0, youtube_id="dQw4w9WgXcQ", title="A scene"
    )
    return member


def _page(client, user):
    return client.get(f"/{user.profile_slug}/").content.decode()


@pytest.mark.django_db
class TestWhoSeesTheControls:
    def test_the_owner_gets_every_pencil_and_the_modals(self, member_client, furnished):
        body = _page(member_client, furnished)
        assert body.count('class="tcard__edit"') == 6
        assert "data-topten-edit" in body
        assert "data-moments-edit" in body
        for name in ("question", "topten", "moments"):
            assert f'data-te-modal="{name}"' in body
        # and each card carries what the modal needs to prefill
        assert 'data-tq-type="film"' in body
        assert 'data-tq-type="director"' in body
        assert 'data-tq-answer="9001"' in body

    def test_a_signed_in_visitor_sees_none_of_it(self, member_client, furnished):
        other = UserFactory(profile_private=False)
        TasteAnswer.objects.bulk_create(
            [
                TasteAnswer(
                    user=other,
                    question=a.question,
                    position=a.position,
                    answer_tmdb_id=a.answer_tmdb_id,
                    answer_person_tmdb_id=a.answer_person_tmdb_id,
                )
                for a in TasteAnswer.objects.filter(user=furnished)
            ]
        )
        Moment.objects.create(user=other, youtube_id="dQw4w9WgXcQ", title="Theirs")
        body = _page(member_client, other)
        assert "tcard" in body and "momentcard" in body
        for marker in (
            "data-tq-edit",
            "data-topten-edit",
            "data-moments-edit",
            'aria-labelledby="te-',
        ):
            assert marker not in body

    def test_a_logged_out_visitor_sees_none_of_it(self, anon_client, furnished):
        body = _page(anon_client, furnished)
        assert "tcard" in body
        for marker in (
            "data-tq-edit",
            "data-topten-edit",
            "data-moments-edit",
            'aria-labelledby="te-',
        ):
            assert marker not in body

    def test_the_moments_box_renders_for_the_owner_even_when_empty(
        self, member_client, member
    ):
        body = _page(member_client, member)
        assert "data-moments-edit" in body
        assert "data-moments-body" in body


@pytest.mark.django_db
class TestChangingOneAnswer:
    def test_a_film_answer_is_replaced_in_place(self, member_client, furnished):
        a = TasteAnswer.objects.filter(user=furnished, position=2).get()
        r = member_client.post(
            "/settings/taste/answer/", {"question": a.question_id, "tmdb_id": 777}
        )
        assert r.status_code == 200
        j = r.json()
        assert j["ok"] is True
        a.refresh_from_db()
        assert (a.answer_tmdb_id, a.answer_person_tmdb_id, a.position) == (777, None, 2)
        # the card the page swaps in names the row and shows the new film
        assert f'data-tq="{a.question_id}"' in j["html"]
        assert "Film 777" in j["html"]
        assert 'data-tq-answer="777"' in j["html"]
        assert "data-tq-edit" in j["html"]  # the pencil comes back with it
        assert TasteAnswer.objects.filter(user=furnished).count() == 6

    def test_a_director_answer_takes_a_person_id(self, member_client, furnished):
        a = TasteAnswer.objects.filter(user=furnished, position=5).get()
        r = member_client.post(
            "/settings/taste/answer/", {"question": a.question_id, "tmdb_id": 4242}
        )
        assert r.status_code == 200
        a.refresh_from_db()
        assert (a.answer_tmdb_id, a.answer_person_tmdb_id) == (None, 4242)
        assert "Director 4242" in r.json()["html"]
        assert 'data-tq-type="director"' in r.json()["html"]

    def test_only_an_answer_already_on_the_page_can_change(
        self, member_client, furnished
    ):
        unanswered = (
            TasteQuestion.objects.filter(type=TasteQuestion.Type.FILM)
            .exclude(answers__user=furnished)
            .first()
        )
        r = member_client.post(
            "/settings/taste/answer/", {"question": unanswered.id, "tmdb_id": 777}
        )
        assert r.status_code == 404
        assert r.json()["error"] == "not_answered"
        assert TasteAnswer.objects.filter(user=furnished).count() == 6

    def test_a_pick_tmdb_cannot_resolve_is_refused(self, member_client, furnished):
        a = TasteAnswer.objects.filter(user=furnished, position=0).get()
        with patch("accounts.views.movie_basics", return_value=None):
            r = member_client.post(
                "/settings/taste/answer/", {"question": a.question_id, "tmdb_id": 1}
            )
        assert r.status_code == 404
        a.refresh_from_db()
        assert a.answer_tmdb_id == 600

    def test_garbage_is_a_400(self, member_client, furnished):
        r = member_client.post(
            "/settings/taste/answer/", {"question": "x", "tmdb_id": "y"}
        )
        assert r.status_code == 400

    def test_it_is_members_only(self, anon_client, furnished):
        a = TasteAnswer.objects.filter(user=furnished).first()
        r = anon_client.post(
            "/settings/taste/answer/", {"question": a.question_id, "tmdb_id": 777}
        )
        assert r.status_code in (302, 403)
        a.refresh_from_db()
        assert a.answer_tmdb_id == 600


@pytest.mark.django_db
class TestTheTopTenModal:
    def _post(self, client, ids):
        return client.post(
            "/settings/top-ten/", {f"fav_{i + 1}": v for i, v in enumerate(ids)}
        )

    def test_ten_films_save_and_come_back_rendered(self, member_client, furnished):
        r = self._post(member_client, range(201, 211))
        assert r.status_code == 200
        furnished.refresh_from_db()
        assert furnished.fav_films == list(range(201, 211))
        html = r.json()["html"]
        assert "Film 201" in html and "Film 210" in html
        assert html.count('class="toprow"') == 10

    def test_a_partial_list_is_refused_with_the_settings_wording(
        self, member_client, furnished
    ):
        r = self._post(member_client, range(201, 205))
        assert r.status_code == 400
        assert "all or nothing" in r.json()["error"]
        furnished.refresh_from_db()
        assert furnished.fav_films == list(range(101, 111))

    def test_a_duplicate_is_refused(self, member_client, furnished):
        r = self._post(member_client, [201] * 10)
        assert r.status_code == 400
        assert "one Top Ten rank" in r.json()["error"]

    def test_clearing_every_slot_empties_the_list(self, member_client, furnished):
        r = self._post(member_client, [""] * 10)
        assert r.status_code == 200
        furnished.refresh_from_db()
        assert furnished.fav_films == []
        html = r.json()["html"]
        assert html.count("toprow--empty") == 10
        assert "Build your top 10." in html

    def test_it_is_members_only(self, anon_client, furnished):
        r = self._post(anon_client, range(201, 211))
        assert r.status_code in (302, 403)


@pytest.mark.django_db
class TestTheMomentsModal:
    def _post(self, client, rows):
        return client.post(
            "/settings/moments/",
            {
                "moment_youtube": [r[0] for r in rows],
                "moment_title": [r[1] for r in rows],
            },
        )

    def test_add_edit_and_reorder_in_one_save(self, member_client, furnished):
        r = self._post(
            member_client,
            [
                ("https://youtu.be/aaaaaaaaaaa", "First"),
                ("dQw4w9WgXcQ", "A scene, retitled"),
            ],
        )
        assert r.status_code == 200
        got = list(furnished.moments.values_list("youtube_id", "title", "position"))
        assert got == [
            ("aaaaaaaaaaa", "First", 0),
            ("dQw4w9WgXcQ", "A scene, retitled", 1),
        ]
        html = r.json()["html"]
        assert 'data-moment-vid="aaaaaaaaaaa"' in html
        assert "A scene, retitled" in html

    def test_removing_the_last_one_swaps_in_the_empty_state(
        self, member_client, furnished
    ):
        r = self._post(member_client, [])
        assert r.status_code == 200
        assert furnished.moments.count() == 0
        assert "Add a moment" in r.json()["html"]
        assert "momentcard" not in r.json()["html"]

    def test_a_bad_link_is_refused_and_nothing_changes(self, member_client, furnished):
        r = self._post(member_client, [("not a link", "Title")])
        assert r.status_code == 400
        assert "YouTube link" in r.json()["error"]
        assert list(furnished.moments.values_list("youtube_id", flat=True)) == [
            "dQw4w9WgXcQ"
        ]

    def test_a_title_is_required(self, member_client, furnished):
        r = self._post(member_client, [("dQw4w9WgXcQ", "")])
        assert r.status_code == 400
        assert "needs a title" in r.json()["error"]

    def test_it_is_members_only(self, anon_client, furnished):
        r = self._post(anon_client, [("dQw4w9WgXcQ", "Theirs")])
        assert r.status_code in (302, 403)
        assert furnished.moments.count() == 1


@pytest.mark.django_db
class TestAMomentIsNamedByYouTube:
    """A pasted link fills the title in from the video's own title on YouTube
    (oEmbed, no key) — the member edits it only if they want to."""

    def test_the_title_endpoint_answers_with_the_videos_title(self, member_client):
        from django.core.cache import cache

        cache.delete("yt_title:dQw4w9WgXcQ")
        with patch("accounts.youtube._get", return_value={"title": "Never Gonna"}) as g:
            r = member_client.get(
                "/settings/moments/youtube-title/",
                {"v": "https://youtu.be/dQw4w9WgXcQ"},
            )
            assert r.json() == {"ok": True, "title": "Never Gonna"}
            # cached: a second ask costs no network
            member_client.get("/settings/moments/youtube-title/", {"v": "dQw4w9WgXcQ"})
        assert g.call_count == 1
        assert "watch%3Fv%3DdQw4w9WgXcQ" in g.call_args[0][0]

    def test_an_outage_or_a_bad_link_answers_with_no_title(self, member_client):
        import urllib.error

        from django.core.cache import cache

        cache.delete("yt_title:bbbbbbbbbbb")
        with patch("accounts.youtube._get", side_effect=urllib.error.URLError("x")):
            r = member_client.get(
                "/settings/moments/youtube-title/", {"v": "bbbbbbbbbbb"}
            )
        assert r.json() == {"ok": True, "title": ""}
        r = member_client.get("/settings/moments/youtube-title/", {"v": "not a link"})
        assert r.json() == {"ok": True, "title": ""}

    def test_it_is_members_only(self, anon_client):
        r = anon_client.get("/settings/moments/youtube-title/", {"v": "dQw4w9WgXcQ"})
        assert r.status_code in (302, 403)

    def test_neither_editor_offers_a_note_field(self, member_client, furnished):
        for url in ("/settings/", f"/{furnished.profile_slug}/"):
            body = member_client.get(url).content.decode()
            assert "moment_desc" not in body
            assert "Why it matters to me" not in body
