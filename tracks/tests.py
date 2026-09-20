"""Tracks — the per-track film limit and the notes default.

The limit is enforced in the service layer (never a DB constraint — it is a
row-count rule, same reasoning as the per-user caps), so that is where the real
coverage sits: the view and the UI both route through ``add_film``.
"""

import pytest

from tests.factories import FilmFactory
from tracks import services
from tracks.models import Track, TrackFilm


def _film(n):
    return FilmFactory(title=f"Film {n}")


@pytest.fixture
def track(member):
    return services.create_track(member, "Rewatch")


@pytest.mark.django_db
class TestTrackDefaults:
    def test_a_new_track_has_no_film_limit(self, track):
        """Off unless the member asks for one."""
        assert track.max_films is None

    def test_a_new_track_starts_with_notes_hidden(self, track):
        """A column of empty note fields reads as unfinished, so it is opt-in."""
        assert track.hide_notes is True


@pytest.mark.django_db
class TestPerTrackLimit:
    def test_add_is_refused_at_the_limit(self, track):
        track.max_films = 2
        track.save(update_fields=["max_films"])
        services.add_film(track, film=_film(1))
        services.add_film(track, film=_film(2))
        with pytest.raises(services.TrackError) as exc:
            services.add_film(track, film=_film(3))
        assert "limited to 2 films" in str(exc.value)
        assert TrackFilm.objects.filter(track=track).count() == 2

    def test_under_the_limit_still_adds(self, track):
        track.max_films = 2
        track.save(update_fields=["max_films"])
        services.add_film(track, film=_film(1))
        assert TrackFilm.objects.filter(track=track).count() == 1

    def test_re_adding_a_film_already_there_is_not_blocked(self, track):
        """The add is idempotent, so being at the limit must not break a repeat
        of something the track already holds."""
        track.max_films = 1
        track.save(update_fields=["max_films"])
        f = _film(1)
        services.add_film(track, film=f)
        services.add_film(track, film=f)  # no TrackError
        assert TrackFilm.objects.filter(track=track).count() == 1

    def test_no_limit_means_no_limit(self, track):
        for i in range(5):
            services.add_film(track, film=_film(i))
        assert TrackFilm.objects.filter(track=track).count() == 5

    def test_the_limit_is_read_under_the_lock(self, track):
        """A stale in-memory Track must not be able to talk its way past a limit
        the owner set after this object was loaded."""
        stale = Track.objects.get(pk=track.pk)  # max_films is None on this copy
        Track.objects.filter(pk=track.pk).update(max_films=1)
        services.add_film(stale, film=_film(1))
        with pytest.raises(services.TrackError):
            services.add_film(stale, film=_film(2))


@pytest.mark.django_db
class TestLimitEndpoint:
    def test_owner_can_set_and_clear_the_limit(self, member, member_client, track):
        url = f"/tracks/{track.slug}/save/"
        r = member_client.post(url, {"max_films": 12}, content_type="application/json")
        assert r.status_code == 200
        track.refresh_from_db()
        assert track.max_films == 12

        r = member_client.post(
            url, {"max_films": None}, content_type="application/json"
        )
        assert r.status_code == 200
        track.refresh_from_db()
        assert track.max_films is None

    def test_a_nonsense_limit_is_refused(self, member_client, track):
        for bad in ("abc", 0, -3):
            r = member_client.post(
                f"/tracks/{track.slug}/save/",
                {"max_films": bad},
                content_type="application/json",
            )
            assert r.status_code == 400, bad
        track.refresh_from_db()
        assert track.max_films is None

    def test_the_site_wide_cap_still_wins(self, member_client, track):
        """A member cannot raise their own ceiling above the global one."""
        r = member_client.post(
            f"/tracks/{track.slug}/save/",
            {"max_films": 10_000},
            content_type="application/json",
        )
        assert r.status_code == 200
        track.refresh_from_db()
        assert track.max_films == services._max_films_per_track()


@pytest.mark.django_db
class TestAddToTrackFromTheFilmModal:
    """The film modal offers the viewer's own tracks and toggles membership."""

    def test_the_picker_lists_my_tracks_and_flags_the_ones_holding_it(
        self, member, member_client, track
    ):
        film = _film(1)
        other = services.create_track(member, "Noirs")
        services.add_film(other, film=film)

        r = member_client.get(f"/tracks/for-film/{film.pk}/")
        assert r.status_code == 200
        by_title = {t["title"]: t["has"] for t in r.json()["tracks"]}
        assert by_title == {"Rewatch": False, "Noirs": True}

    def test_it_never_shows_someone_elses_tracks(self, member_client, track):
        """A track list is not public."""
        from tests.factories import UserFactory

        stranger = UserFactory(profile_slug="stranger")
        services.create_track(stranger, "Private Picks")

        titles = [
            t["title"]
            for t in member_client.get(f"/tracks/for-film/{_film(2).pk}/").json()[
                "tracks"
            ]
        ]
        assert "Private Picks" not in titles
        assert titles == ["Rewatch"]

    def test_a_logged_out_visitor_gets_nothing(self, client):
        film = _film(3)
        r = client.get(f"/tracks/for-film/{film.pk}/")
        assert r.status_code in (302, 403), "the picker is member-only"

    def test_adding_by_film_id_works(self, member, member_client, track):
        """The modal knows our Film pk, not a TMDB id — the add endpoint took
        only the latter, so the modal could not use it."""
        film = _film(4)
        r = member_client.post(
            f"/tracks/{track.slug}/films/add/",
            {"film_id": film.pk},
            content_type="application/json",
        )
        assert r.status_code == 200, r.content
        assert TrackFilm.objects.filter(track=track, film=film).exists()

    def test_adding_a_film_that_does_not_exist_is_refused(self, member_client, track):
        r = member_client.post(
            f"/tracks/{track.slug}/films/add/",
            {"film_id": 99_999_999},
            content_type="application/json",
        )
        assert r.status_code == 404

    def test_removing_by_film_id_works(self, member, member_client, track):
        film = _film(5)
        services.add_film(track, film=film)
        r = member_client.post(
            f"/tracks/{track.slug}/films/remove/",
            {"film_id": film.pk},
            content_type="application/json",
        )
        assert r.status_code == 200
        assert not TrackFilm.objects.filter(track=track, film=film).exists()
