"""The /logger page — the drag-to-rate onboarding surface."""

import pytest

from catalog.views import _collection_sort_name, _pick_unseen
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    LensFactory,
    UserFilmFactory,
)


@pytest.mark.django_db
class TestLoggerPage:
    def test_refresh_button_and_filter_render_even_during_onboarding(
        self, member, member_client
    ):
        # A member on the (pairing) Logger always gets the "show 10 new films"
        # refresh control and the "Show films from" filter dropdown, at any
        # onboarding state (here state 2, the welcome-toast phase).
        member.onboarding_state = 2
        member.save(update_fields=["onboarding_state"])
        r = member_client.get("/logger/")
        assert r.status_code == 200
        body = r.content.decode()
        assert "data-l2-refresh" in body  # refresh button present
        assert "10 New Films, Please" in body  # its label
        assert "data-lg-filter" in body  # filter dropdown present

    def test_includes_film_modal_overlay_css(self, member, member_client):
        # Regression: the Logger tiles open the shared film modal, which only
        # renders as a centered overlay when _film_modal_css.html is included.
        # Without it the modal lays out inline (position:static) and clicking a
        # film "does nothing" visibly.
        body = member_client.get("/logger/").content.decode()
        assert ".modal{position:fixed" in body  # overlay styles present
        assert 'id="film-modal"' in body  # modal markup present

    def test_auteur_dropdown_sorts_by_last_name(self, member, member_client):
        auteurs = LensFactory(slug="auteurs", name="Auteurs")
        # deliberately out of last-name order by FIRST name (Agnès < Akira < Yasujirō)
        for full in ("Yasujirō Ozu", "Agnès Varda", "Akira Kurosawa"):
            CollectionFilmFactory(
                collection=CollectionFactory(lens=auteurs, name=full),
                film__poster_path="/p.jpg",
            )
        groups = member_client.get("/logger/").context["filter_lens_groups"]
        names = [
            i["name"] for g in groups if g["lens"] == "Auteurs" for i in g["items"]
        ]
        # ordered by last name: Kurosawa, Ozu, Varda
        assert names == ["Akira Kurosawa", "Yasujirō Ozu", "Agnès Varda"]


@pytest.mark.django_db
class TestCollectionSortName:
    def test_auteur_uses_last_name_others_use_full_name(self):
        assert _collection_sort_name("Akira Kurosawa", "auteurs") == "kurosawa"
        assert (
            _collection_sort_name("French New Wave", "movements") == "french new wave"
        )
        assert _collection_sort_name("Joel and Ethan Coen", "auteurs") == "coen"


@pytest.mark.django_db
class TestPickUnseen:
    """The server-side exclusion contract the pool relies on. The client tracks
    every film shown this session and passes them all as `exclude`, so the pool
    never repeats a film until reload — this locks the server end of that."""

    def _canon_film(self):
        # Only Collection members with a poster are eligible for the pool.
        return CollectionFilmFactory(film__poster_path="/p.jpg").film

    def test_excluded_ids_are_never_returned(self, member):
        films = [self._canon_film() for _ in range(6)]
        excluded = {films[0].id, films[1].id}
        picked = {f.id for f in _pick_unseen(member, 10, None, list(excluded))}
        assert not (picked & excluded)  # honors the full exclude history
        assert picked  # and still returns the rest

    def test_seen_films_are_never_returned(self, member):
        seen = self._canon_film()
        UserFilmFactory(user=member, film=seen)
        unseen = self._canon_film()
        picked = {f.id for f in _pick_unseen(member, 10)}
        assert seen.id not in picked
        assert unseen.id in picked

    def test_films_without_a_poster_are_skipped(self, member):
        no_poster = CollectionFilmFactory(film__poster_path="").film
        ok = self._canon_film()
        picked = {f.id for f in _pick_unseen(member, 10)}
        assert no_poster.id not in picked
        assert ok.id in picked


@pytest.mark.django_db
class TestExhaustedDropdownData:
    """The Logger dropdown crosses out collections the user has exhausted. The
    server provides the starting per-collection unseen count + each film's
    collection ids so the client can deplete them as films are logged/dismissed."""

    def test_collection_remaining_counts_unseen_only(self, member, member_client):
        lens = LensFactory(slug="lists", name="Lists")
        col = CollectionFactory(lens=lens, name="Noirs")
        seen = CollectionFilmFactory(collection=col, film__poster_path="/p.jpg").film
        CollectionFilmFactory(collection=col, film__poster_path="/p.jpg")  # unseen
        UserFilmFactory(user=member, film=seen)
        ctx = member_client.get("/logger/").context
        # 2 films in the collection, 1 seen -> 1 remaining
        assert ctx["collection_remaining"][col.id] == 1

    def test_fully_seen_collection_is_zero(self, member, member_client):
        lens = LensFactory(slug="lists", name="Lists")
        col = CollectionFactory(lens=lens, name="Done")
        cf = CollectionFilmFactory(collection=col, film__poster_path="/p.jpg")
        UserFilmFactory(user=member, film=cf.film)
        ctx = member_client.get("/logger/").context
        assert ctx["collection_remaining"][col.id] == 0  # exhausted at load

    def test_pool_films_carry_collection_ids(self, member, member_client):
        lens = LensFactory(slug="lists", name="Lists")
        col = CollectionFactory(lens=lens, name="Noirs")
        CollectionFilmFactory(collection=col, film__poster_path="/p.jpg")
        pool = member_client.get("/logger/").context["pool_films"]
        assert pool  # a poster-bearing member is eligible
        assert col.id in pool[0]["collection_ids"]
