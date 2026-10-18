"""The Scoring Timeline, which lives on /settings: a film subject opens the
shared film modal (not TMDB) — the view enriches each shown film item with the
modal payload. The "Load more" endpoint is the member's own record only."""

from decimal import Decimal

import pytest
from django.urls import reverse

from scoring import mutations
from tests.factories import CollectionFilmFactory, UserFactory


def _watched(member, title="Persona"):
    cf = CollectionFilmFactory(film__title=title, film__poster_path="/p.jpg")
    mutations.log_film(member, cf.film, Decimal("0.5"))
    return cf.film


@pytest.mark.django_db
class TestTimelineFilmModal:
    def test_film_item_carries_modal_payload(self, member, member_client):
        film = _watched(member)
        resp = member_client.get(reverse("account_settings"))
        rows = resp.context["timeline_rows"]
        film_row = next(r for r in rows if r["icon"] == "film")
        it = film_row["items"][0]
        # a modal trigger, not a link: carries the film's modal payload
        assert it["film"]["film_id"] == film.id
        assert it["film"]["title"] == "Persona"
        assert it["film"]["tmdb_url"]  # the modal's poster link still points to TMDB
        # rendered as a data-film trigger (the delegated handler opens the modal)
        assert f'data-film-id="{film.id}"' in resp.content.decode()

    def test_load_more_endpoint_enriches_film_items(self, member, member_client):
        film = _watched(member)
        resp = member_client.get(
            reverse("profile_timeline", args=[member.profile_slug]) + "?page=1"
        )
        data = resp.json()
        film_rows = [r for r in data["rows"] if r["icon"] == "film"]
        assert film_rows
        it = film_rows[0]["items"][0]
        assert it["film"]["film_id"] == film.id
        assert it["url"] == ""  # never a TMDB link

    def test_the_timeline_is_not_on_the_member_page(self, member, member_client):
        """It moved to /settings, so a profile — the member's own included —
        no longer carries the ledger of how the score was built."""
        _watched(member)
        body = member_client.get(
            reverse("profile", args=[member.profile_slug])
        ).content.decode()
        assert "Scoring Timeline" not in body
        assert "data-timeline" not in body

    def test_another_members_timeline_is_not_readable(self, member_client):
        """The record is private now, whatever that member's profile privacy."""
        other = UserFactory(profile_slug="someone-else", profile_private=False)
        r = member_client.get(reverse("profile_timeline", args=[other.profile_slug]))
        assert r.status_code == 404

    def test_an_anonymous_visitor_gets_no_timeline(self, member, client):
        _watched(member)
        r = client.get(reverse("profile_timeline", args=[member.profile_slug]))
        assert r.status_code in (302, 404)  # login redirect or not-found
