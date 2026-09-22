"""Tracks — the per-track film limit and the notes default.

The limit is enforced in the service layer (never a DB constraint — it is a
row-count rule, same reasoning as the per-user caps), so that is where the real
coverage sits: the view and the UI both route through ``add_film``.
"""

import json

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


@pytest.mark.django_db
class TestTrackOrder:
    """A member's own top-down order of their tracks, set by dragging.

    ``Track.position`` is a STORED display-order column — normally forbidden —
    allowed on the same grounds as ``TrackFilm.position``: the order is the
    member's arbitrary choice and follows from no natural key.
    """

    def test_untouched_tracks_list_newest_first(self, member):
        """Every track starts at position 0, so the created_at tiebreak decides
        — a brand-new track still turns up at the top."""
        first = services.create_track(member, "First")
        second = services.create_track(member, "Second")
        third = services.create_track(member, "Third")
        assert [t.pk for t in Track.objects.filter(user=member)] == [
            third.pk,
            second.pk,
            first.pk,
        ]

    def test_reorder_sets_the_given_order(self, member):
        a = services.create_track(member, "A")
        b = services.create_track(member, "B")
        c = services.create_track(member, "C")
        services.reorder_tracks(member, [b.slug, c.slug, a.slug])
        assert [t.title for t in Track.objects.filter(user=member)] == ["B", "C", "A"]

    def test_a_track_left_out_keeps_its_place_after_the_rest(self, member):
        """A client working from a stale page must not silently drop a track it
        never knew about."""
        a = services.create_track(member, "A")
        b = services.create_track(member, "B")
        services.create_track(member, "C")  # not mentioned in the reorder
        services.reorder_tracks(member, [b.slug, a.slug])
        titles = [t.title for t in Track.objects.filter(user=member)]
        assert titles[:2] == ["B", "A"]
        assert titles[2] == "C"

    def test_another_members_track_is_ignored(self, member, django_user_model):
        """Slugs are globally unique, so a stray one must not be reorderable by
        whoever posts it."""
        mine = services.create_track(member, "Mine")
        other = django_user_model.objects.create_user(
            email="other@example.test", password="x"
        )
        theirs = services.create_track(other, "Theirs")
        before = Track.objects.get(pk=theirs.pk).position
        services.reorder_tracks(member, [theirs.slug, mine.slug])
        assert Track.objects.get(pk=theirs.pk).position == before
        assert Track.objects.get(pk=mine.pk).position == 0

    def test_positions_are_compacted_with_no_gaps(self, member):
        a = services.create_track(member, "A")
        b = services.create_track(member, "B")
        c = services.create_track(member, "C")
        services.reorder_tracks(member, [c.slug, a.slug, b.slug])
        assert sorted(
            Track.objects.filter(user=member).values_list("position", flat=True)
        ) == [0, 1, 2]


@pytest.mark.django_db
class TestTrackReorderEndpoint:
    URL = "/tracks/reorder/"

    def test_it_persists_the_posted_order(self, member, member_client):
        a = services.create_track(member, "A")
        b = services.create_track(member, "B")
        resp = member_client.post(
            self.URL,
            data=json.dumps({"slugs": [b.slug, a.slug]}),
            content_type="application/json",
        )
        assert resp.status_code == 200 and resp.json()["ok"] is True
        assert [t.title for t in Track.objects.filter(user=member)] == ["B", "A"]

    def test_a_non_list_body_is_rejected(self, member_client):
        resp = member_client.post(
            self.URL,
            data=json.dumps({"slugs": "nope"}),
            content_type="application/json",
        )
        assert resp.status_code == 400

    def test_anonymous_visitors_cannot_reorder(self, member, anon_client):
        a = services.create_track(member, "A")
        b = services.create_track(member, "B")
        resp = anon_client.post(
            self.URL,
            data=json.dumps({"slugs": [a.slug, b.slug]}),
            content_type="application/json",
        )
        assert resp.status_code == 302  # bounced to sign-in, nothing written
        # Untouched: still the default newest-first, not the posted A-then-B.
        assert [t.title for t in Track.objects.filter(user=member)] == ["B", "A"]

    def test_one_member_cannot_reorder_anothers(
        self, member, member_client, django_user_model
    ):
        """The endpoint takes no slug in its path, so ownership is enforced
        inside the service rather than by a lookup."""
        other = django_user_model.objects.create_user(
            email="other2@example.test", password="x"
        )
        x = services.create_track(other, "X")
        y = services.create_track(other, "Y")
        member_client.post(
            self.URL,
            data=json.dumps({"slugs": [x.slug, y.slug]}),
            content_type="application/json",
        )
        assert [t.title for t in Track.objects.filter(user=other)] == ["Y", "X"]
