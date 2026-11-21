"""The member page's fifth Canon box: Watch Guides, and the explorer it opens —
every canon film's guide laid out by year of release, one square per film,
filled for the films this member has seen."""

import re
from datetime import date

import pytest

from accounts.models import UserFilm
from catalog.guide_explorer import explorer_payload
from catalog.models import Lens, WatchGuide
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    UserFactory,
)


def _lens(slug):
    return Lens.objects.get(slug=slug)


def _guided(title, year, lens="movements", director="A Director", leads=None):
    film = FilmFactory(title=title, release_date=date(year, 5, 1), director=director)
    CollectionFilmFactory(film=film, collection=CollectionFactory(lens=_lens(lens)))
    leads = leads or ["It [[matters]].", "Two.", "Three.", "Four.", "Five."]
    case = [{"lead": lead, "text": "Because."} for lead in leads]
    WatchGuide.objects.create(film=film, case=case, briefing=case)
    return film


@pytest.fixture
def canon():
    return {
        "old": _guided("Old Film", 1931, lens="lists"),
        "mid": _guided("Mid Film", 1973, lens="auteurs", director="Víctor Erice"),
        "new": _guided("New Film", 2019),
    }


@pytest.fixture
def member(canon):
    user = UserFactory()
    UserFilm.objects.create(user=user, film=canon["mid"])
    return user


def _page(client, user):
    return client.get(f"/{user.profile_slug}/").content.decode()


@pytest.mark.django_db
class TestTheBox:
    def test_it_sits_after_the_lenses_and_before_goals(self, client, member):
        client.force_login(member)
        body = _page(client, member)
        lists = body.index('id="lenstab-lists"')
        guides = body.index('id="lenstab-guides"')
        assert lists < guides
        if 'id="lenstab-goals"' in body:
            assert guides < body.index('id="lenstab-goals"')

    def test_it_counts_the_guides_and_what_this_member_has_seen(self, client, member):
        client.force_login(member)
        box = re.search(
            r'<button[^>]*data-lensbox="guides".*?</button>',
            _page(client, member),
            re.S,
        ).group(0)
        assert "Watch Guides" in box
        assert "3 guides<i>/</i>33% seen" in box

    def test_a_visitor_sees_the_box_too(self, client, member):
        assert 'data-lensbox="guides"' in _page(client, member)

    def test_its_panel_is_ready_to_fill_itself(self, client, member):
        body = _page(client, member)
        assert 'id="lenspanel-guides"' in body
        assert f'data-url="/{member.profile_slug}/watch-guides.json"' in body


@pytest.mark.django_db
class TestThePayload:
    def test_every_guided_canon_film_in_release_order(self, canon):
        films = explorer_payload(set())["films"]
        assert [f["t"] for f in films] == ["Old Film", "Mid Film", "New Film"]

    def test_a_film_carries_what_the_card_shows(self, canon):
        mid = explorer_payload(set())["films"][1]
        assert mid["id"] == canon["mid"].tmdb_id
        assert mid["y"] == 1973
        assert mid["d"] == "Víctor Erice"
        assert mid["l"] == "a"
        assert mid["c"] == "It matters."
        assert re.fullmatch(r"\d+\.\d\d", mid["v"])

    def test_seen_is_this_members_own(self, canon, member):
        assert explorer_payload({canon["mid"].pk})["seen"] == [1]
        assert explorer_payload(set())["seen"] == []

    def test_a_film_without_a_guide_or_outside_the_canon_is_left_out(self, canon):
        CollectionFilmFactory(film=FilmFactory(title="No Guide"))
        loose = FilmFactory(title="In No Collection")
        point = [{"lead": "A.", "text": "B."}] * 5
        WatchGuide.objects.create(film=loose, case=point, briefing=point)
        titles = [f["t"] for f in explorer_payload(set())["films"]]
        assert "No Guide" not in titles and "In No Collection" not in titles

    def test_a_film_in_several_lenses_says_so(self, canon):
        CollectionFilmFactory(
            film=canon["new"], collection=CollectionFactory(lens=_lens("lists"))
        )
        new = explorer_payload(set())["films"][2]
        assert set(new["l"]) == {"m", "l"}

    def test_a_film_names_its_collections_for_the_tooltip(self, canon):
        extra = CollectionFactory(lens=_lens("lists"), name="Aardvark Classics")
        CollectionFilmFactory(film=canon["new"], collection=extra)
        payload = explorer_payload(set())
        new = payload["films"][2]
        names = [payload["colls"][k] for k in new["k"]]
        assert "Aardvark Classics" in names and len(names) == 2
        assert payload["colls"] == sorted(payload["colls"], key=str.casefold)

    def test_the_card_has_no_lens_chips_and_a_collections_tooltip(self, client, member):
        page = _page(client, member)
        script = page.split("data-wgx-facts")[1]
        assert "LENS[" not in script and "f.l.split" not in script
        assert (
            "tip-rich__wrap" in script
            and '<span class="tip-rich__head">Collections</span>'
            in script.replace("'", '"')
        )


@pytest.mark.django_db
class TestTheEndpoint:
    def test_it_answers_for_a_public_profile_to_anyone(self, client, member):
        resp = client.get(f"/{member.profile_slug}/watch-guides.json")
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["films"]) == 3 and body["seen"] == [1]

    def test_a_private_profile_answers_only_its_owner(self, client, member):
        member.profile_private = True
        member.save()
        assert (
            client.get(f"/{member.profile_slug}/watch-guides.json").status_code == 404
        )
        client.force_login(member)
        assert (
            client.get(f"/{member.profile_slug}/watch-guides.json").status_code == 200
        )

    def test_an_unknown_member_is_not_found(self, client, canon):
        assert client.get("/nobody-here/watch-guides.json").status_code == 404
