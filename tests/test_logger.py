"""The /logger page — the drag-to-rate onboarding surface."""

import pytest

from catalog.views import _pick_unseen
from tests.factories import CollectionFilmFactory, UserFilmFactory


@pytest.mark.django_db
class TestLoggerPage:
    def test_refresh_button_and_filter_render_even_during_onboarding(
        self, member, member_client
    ):
        # The filter used to be hidden at onboarding_state == 1; it must now always
        # render, alongside the "Get 5 New Films" refresh control.
        member.onboarding_state = 1
        member.save(update_fields=["onboarding_state"])
        r = member_client.get("/logger/")
        assert r.status_code == 200
        body = r.content.decode()
        assert "data-lg-refresh" in body  # refresh button present
        assert "Get 5 New Films" in body  # its tooltip text
        assert "data-lg-filter" in body  # filter dropdown present at state 1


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
