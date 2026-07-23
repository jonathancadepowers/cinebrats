"""Profile timeline: a film subject opens the shared film modal (not TMDB) —
the view enriches each shown film item with the modal payload."""

from decimal import Decimal

import pytest
from django.urls import reverse

from scoring import mutations
from tests.factories import CollectionFilmFactory


def _watched(member, title="Persona"):
    cf = CollectionFilmFactory(film__title=title, film__poster_path="/p.jpg")
    mutations.log_film(member, cf.film, Decimal("0.5"))
    return cf.film


@pytest.mark.django_db
class TestTimelineFilmModal:
    def test_film_item_carries_modal_payload(self, member, member_client):
        film = _watched(member)
        resp = member_client.get(reverse("profile", args=[member.profile_slug]))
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
