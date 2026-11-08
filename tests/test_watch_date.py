"""``log_date`` vs ``watch_date`` — when you told us, and when you actually saw it.

These were one column (``created_at``) that meant different things depending on
how the row got created: the day you logged it for a manual log, the Letterboxd
diary date for an import. They're separate now, and ``backdated`` is gone — a
backdated film is simply one with no watch date.
"""

from datetime import date, timedelta

import pytest
from django.utils import timezone

from accounts.models import UserFilm
from tests.factories import CollectionFilmFactory, FilmFactory, UserFactory


def _canon_film():
    return CollectionFilmFactory(film=FilmFactory()).film


@pytest.mark.django_db
class TestLogging:
    def test_a_plain_log_is_watched_today(self, member, member_client):
        film = _canon_film()
        member_client.post(f"/films/{film.id}/log/", {"rating": "0.75"})
        uf = UserFilm.objects.get(user=member, film=film)
        assert uf.watch_date == timezone.localdate()
        assert uf.log_date.date() == timezone.localdate()

    def test_a_past_watch_date_is_honoured(self, member, member_client):
        film = _canon_film()
        member_client.post(
            f"/films/{film.id}/log/", {"rating": "0.5", "watch_date": "1999-03-31"}
        )
        uf = UserFilm.objects.get(user=member, film=film)
        assert uf.watch_date == date(1999, 3, 31)
        # ...but it was logged today: that's when the score moved
        assert uf.log_date.date() == timezone.localdate()

    def test_unknown_stores_no_watch_date(self, member, member_client):
        film = _canon_film()
        member_client.post(
            f"/films/{film.id}/log/", {"rating": "0.5", "watch_date": "unknown"}
        )
        assert UserFilm.objects.get(user=member, film=film).watch_date is None

    def test_a_future_date_is_clamped_to_today(self, member, member_client):
        """You cannot have watched a film tomorrow."""
        film = _canon_film()
        soon = (timezone.localdate() + timedelta(days=30)).isoformat()
        member_client.post(
            f"/films/{film.id}/log/", {"rating": "0.5", "watch_date": soon}
        )
        assert (
            UserFilm.objects.get(user=member, film=film).watch_date
            == timezone.localdate()
        )

    def test_a_junk_date_is_refused(self, member, member_client):
        film = _canon_film()
        r = member_client.post(
            f"/films/{film.id}/log/", {"rating": "0.5", "watch_date": "last tuesday"}
        )
        assert r.status_code == 400
        assert not UserFilm.objects.filter(user=member, film=film).exists()

    def test_re_rating_leaves_the_watch_date_alone(self, member, member_client):
        """The watch date is set once, on the log; a re-rate must not reset it."""
        film = _canon_film()
        member_client.post(
            f"/films/{film.id}/log/", {"rating": "0.5", "watch_date": "2001-01-01"}
        )
        member_client.post(f"/films/{film.id}/log/", {"rating": "0.9"})
        uf = UserFilm.objects.get(user=member, film=film)
        assert uf.watch_date == date(2001, 1, 1)
        assert str(uf.rating) == "0.90"


@pytest.mark.django_db
class TestChangingItLater:
    def _logged(self, client, film):
        client.post(f"/films/{film.id}/log/", {"rating": "0.5"})

    def test_a_member_can_change_it_at_any_time(self, member, member_client):
        film = _canon_film()
        self._logged(member_client, film)
        r = member_client.post(
            f"/films/{film.id}/watch-date/", {"watch_date": "1988-07-16"}
        )
        assert r.json()["ok"] is True
        assert UserFilm.objects.get(user=member, film=film).watch_date == date(
            1988, 7, 16
        )

    def test_it_can_be_cleared_to_unknown(self, member, member_client):
        film = _canon_film()
        self._logged(member_client, film)
        member_client.post(f"/films/{film.id}/watch-date/", {"watch_date": "unknown"})
        assert UserFilm.objects.get(user=member, film=film).watch_date is None

    def test_changing_it_is_not_a_scoring_event(self, member, member_client):
        """The score moved the day it was logged; moving the watch date must not
        touch the score or write a ledger event."""
        from scoring.models import ScoreEventItem, UserScore

        film = _canon_film()
        self._logged(member_client, film)
        before_score = UserScore.objects.get(user=member).total_score
        before_items = ScoreEventItem.objects.filter(user=member).count()

        member_client.post(
            f"/films/{film.id}/watch-date/", {"watch_date": "1970-01-01"}
        )

        assert UserScore.objects.get(user=member).total_score == before_score
        assert ScoreEventItem.objects.filter(user=member).count() == before_items

    def test_log_date_never_moves(self, member, member_client):
        film = _canon_film()
        self._logged(member_client, film)
        was = UserFilm.objects.get(user=member, film=film).log_date
        member_client.post(
            f"/films/{film.id}/watch-date/", {"watch_date": "1970-01-01"}
        )
        assert UserFilm.objects.get(user=member, film=film).log_date == was

    def test_an_unlogged_film_cannot_have_one(self, member_client):
        film = _canon_film()
        r = member_client.post(
            f"/films/{film.id}/watch-date/", {"watch_date": "2020-01-01"}
        )
        assert r.status_code == 404

    def test_it_is_owner_only(self, member, member_client):
        """Another member's log is not yours to edit."""
        film = _canon_film()
        self._logged(member_client, film)
        other = UserFactory()
        from django.test import Client

        c = Client()
        c.force_login(other)
        r = c.post(f"/films/{film.id}/watch-date/", {"watch_date": "2020-01-01"})
        assert r.status_code == 404  # they have no row for it
        assert (
            UserFilm.objects.get(user=member, film=film).watch_date
            == timezone.localdate()
        )


@pytest.mark.django_db
class TestTheModalReadsItBack:
    def test_the_modal_endpoint_reports_the_stored_date(self, member_client):
        film = _canon_film()
        member_client.post(
            f"/films/{film.id}/log/", {"rating": "0.5", "watch_date": "1994-10-14"}
        )
        j = member_client.get(f"/film/{film.id}/data/").json()
        assert j["film"]["watch_date"] == "1994-10-14"
        assert j["film"]["seen"] is True

    def test_an_unknown_date_reads_back_as_empty(self, member_client):
        film = _canon_film()
        member_client.post(
            f"/films/{film.id}/log/", {"rating": "0.5", "watch_date": "unknown"}
        )
        j = member_client.get(f"/film/{film.id}/data/").json()
        assert j["film"]["watch_date"] == ""
        assert j["film"]["seen"] is True

    def test_an_unlogged_film_reports_no_date(self, member_client):
        film = _canon_film()
        j = member_client.get(f"/film/{film.id}/data/").json()
        assert j["film"]["watch_date"] == ""
        assert j["film"]["seen"] is False


class TestTheResaveToastNamesBothThings:
    def test_the_modal_says_rating_or_watch_date_on_a_resave(self):
        """Saving a logged film's panel can change the rating, the watch
        date, or both — the toast used to claim a rating change ("now 0.46")
        even when only the date moved."""
        from pathlib import Path

        from django.conf import settings

        src = (
            Path(settings.BASE_DIR) / "templates/partials/_film_modal_js.html"
        ).read_text()
        assert "'Updated rating/watch date for '" in src
        assert "Rating updated for" not in src
