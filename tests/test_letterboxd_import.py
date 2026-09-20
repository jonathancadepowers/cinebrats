"""Letterboxd data-export import — parsing, film resolution, the write path,
and the /settings endpoints. The background worker (``run_import``) is called
directly (never through a real thread) per the repo's convention for testing
in-process daemon-thread jobs (see ``campaigns.tests`` / ``run_validation``).
"""

import io
import zipfile
from decimal import Decimal

import pytest
from django.utils import timezone

from accounts.letterboxd import (
    DEFAULT_RATING_MAP,
    LetterboxdImportError,
    normalize_rating_map,
    parse_export,
    parse_lists,
    resolve_film,
    run_import,
)
from accounts.models import LetterboxdImport, UserFilm
from catalog.tmdb import TMDBError
from tests.factories import FilmFactory, UserFilmFactory
from tracks.models import Track, TrackFilm


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


DIARY = (
    "Date,Name,Year,Letterboxd URI,Rating,Rewatch,Tags,Watched Date\n"
    "2023-10-01,A Clockwork Orange,1971,https://boxd.it/one,5,,,2008-09-04\n"
)
RATINGS = (
    "Date,Name,Year,Letterboxd URI,Rating\n"
    # A different, per-film URI than diary.csv uses for the same title/year —
    # this is real Letterboxd export behavior (see parse_export's docstring).
    "2023-10-01,A Clockwork Orange,1971,https://boxd.it/two,5\n"
    "2023-10-01,In the Mood for Love,2000,https://boxd.it/three,3\n"
)
WATCHED = (
    "Date,Name,Year,Letterboxd URI\n"
    "2023-10-01,A Clockwork Orange,1971,https://boxd.it/two\n"
    "2023-10-01,In the Mood for Love,2000,https://boxd.it/three\n"
)


class TestParseExport:
    def test_merges_diary_ratings_and_watched_by_title_and_year(self):
        films = parse_export(
            _zip({"diary.csv": DIARY, "ratings.csv": RATINGS, "watched.csv": WATCHED})
        )
        assert (
            len(films) == 2
        )  # not 4 — diary/ratings' differing URIs must not split the film
        by_title = {f["title"]: f for f in films}
        assert by_title["A Clockwork Orange"]["rating"] == 5.0
        assert (
            by_title["A Clockwork Orange"]["watched_date"].isoformat() == "2008-09-04"
        )
        assert by_title["In the Mood for Love"]["watched_date"] is None

    def test_watched_only_film_has_no_rating_or_date(self):
        films = parse_export(_zip({"watched.csv": WATCHED}))
        assert all(f["rating"] is None and f["watched_date"] is None for f in films)

    def test_earliest_diary_entry_wins_on_a_rewatch(self):
        diary = (
            "Date,Name,Year,Letterboxd URI,Rating,Rewatch,Tags,Watched Date\n"
            "2023-01-01,Rewatched Film,1999,https://boxd.it/a,4,,,2020-01-01\n"
            "2023-06-01,Rewatched Film,1999,https://boxd.it/b,5,true,,2010-01-01\n"
        )
        films = parse_export(_zip({"diary.csv": diary}))
        assert len(films) == 1
        assert films[0]["watched_date"].isoformat() == "2010-01-01"

    def test_empty_export_raises(self):
        with pytest.raises(LetterboxdImportError):
            parse_export(
                _zip({"profile.csv": "Date Joined,Username\n2020-01-01,someone\n"})
            )

    def test_not_a_zip_raises(self):
        with pytest.raises(LetterboxdImportError):
            parse_export(b"not a zip file")


# A real Letterboxd export always carries diary/ratings/watched alongside any
# lists/ folder; parse_export requires at least one non-empty to avoid raising
# LetterboxdImportError, so the list-only tests below pair LIST_ONE with this.
WATCHED_MIN = "Date,Name,Year,Letterboxd URI\n2023-01-01,Placeholder Film,1990,https://boxd.it/z\n"

LIST_ONE = (
    "Date,Name,Description\n"
    '2023-01-01,My Favorites,"A short description, with a comma"\n'
    "\n"
    "Position,Name,Year,Letterboxd URI\n"
    "1,A Clockwork Orange,1971,https://boxd.it/x\n"
    "2,In the Mood for Love,2000,https://boxd.it/y\n"
)


class TestParseLists:
    def test_parses_title_description_and_films_in_order(self):
        lists = parse_lists(_zip({"lists/my-favorites.csv": LIST_ONE}))
        assert len(lists) == 1
        lst = lists[0]
        assert lst["title"] == "My Favorites"
        assert lst["description"] == "A short description, with a comma"
        assert lst["films"] == [
            {"title": "A Clockwork Orange", "year": 1971},
            {"title": "In the Mood for Love", "year": 2000},
        ]

    def test_no_lists_folder_yields_nothing(self):
        assert parse_lists(_zip({"diary.csv": DIARY})) == []

    def test_not_a_zip_yields_nothing_rather_than_raising(self):
        assert parse_lists(b"not a zip file") == []


@pytest.mark.django_db
class TestResolveFilm:
    def test_a_local_match_is_used_without_calling_tmdb(self, monkeypatch):
        FilmFactory(title="Stalker", release_date="1979-05-25")

        def _boom(*a, **k):
            raise AssertionError("TMDB should not be called for a local match")

        monkeypatch.setattr("accounts.letterboxd.search_movie", _boom)
        film = resolve_film("Stalker", 1979)
        assert film is not None
        assert film.title == "Stalker"

    def test_falls_back_to_tmdb_search_and_sync(self, monkeypatch):
        hit = {
            "id": 42,
            "title": "Le Samourai",
            "original_title": "Le Samourai",
            "release_date": "1967-10-25",
            "popularity": 10,
        }
        monkeypatch.setattr("accounts.letterboxd.search_movie", lambda t, y: [hit])
        created = FilmFactory(
            tmdb_id=42, title="Le Samourai", release_date="1967-10-25"
        )
        monkeypatch.setattr(
            "accounts.letterboxd.sync_film", lambda tmdb_id: (created, False)
        )
        film = resolve_film("Le Samourai", 1967)
        assert film == created

    def test_no_convincing_hit_returns_none(self, monkeypatch):
        monkeypatch.setattr(
            "accounts.letterboxd.search_movie",
            lambda t, y: [
                {
                    "title": "Completely Different Movie",
                    "original_title": "",
                    "release_date": "2001-01-01",
                    "popularity": 1,
                }
            ],
        )
        assert resolve_film("Some Obscure Title", 1985) is None

    def test_a_tmdb_error_on_search_is_swallowed(self, monkeypatch):
        def _raise(*a, **k):
            raise TMDBError("boom")

        monkeypatch.setattr("accounts.letterboxd.search_movie", _raise)
        assert resolve_film("Anything", 2000) is None


@pytest.mark.django_db
class TestNormalizeRatingMap:
    def test_missing_input_falls_back_to_defaults(self):
        assert normalize_rating_map(None) == DEFAULT_RATING_MAP
        assert normalize_rating_map("") == DEFAULT_RATING_MAP

    def test_a_custom_value_is_used_and_clamped(self):
        out = normalize_rating_map('{"5.0": 0.95, "1.0": 3, "2.0": -1}')
        assert out["5.0"] == 0.95
        assert out["1.0"] == 1.0  # clamped down from 3
        assert out["2.0"] == 0.0  # clamped up from -1

    def test_unknown_keys_are_ignored_and_missing_keys_keep_the_default(self):
        out = normalize_rating_map('{"9.9": 1.0}')
        assert "9.9" not in out
        assert out == DEFAULT_RATING_MAP

    def test_garbage_input_falls_back_to_defaults(self):
        assert normalize_rating_map("not json") == DEFAULT_RATING_MAP
        assert normalize_rating_map('["a", "list"]') == DEFAULT_RATING_MAP


@pytest.mark.django_db
class TestRunImport:
    def test_the_letterboxd_diary_date_becomes_the_watch_date(
        self, member, monkeypatch
    ):
        film = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        row = LetterboxdImport.objects.create(user=member)

        run_import(row.pk, _zip({"diary.csv": DIARY}))

        row.refresh_from_db()
        assert row.status == LetterboxdImport.Status.COMPLETED
        assert row.imported == 1
        assert row.skipped == 0
        uf = UserFilm.objects.get(user=member, film=film)
        assert uf.rating == Decimal("1.00")  # Letterboxd 5.0 stars -> CineBrats 1.0
        # the diary date is WHEN THEY WATCHED IT...
        assert uf.watch_date.isoformat() == "2008-09-04"
        # ...while log_date is when the import ran, i.e. now
        assert (timezone.now() - uf.log_date).total_seconds() < 300

    def test_no_diary_date_imports_with_no_watch_date(self, member, monkeypatch):
        film = FilmFactory(title="Ratings Only Film", release_date="1990-01-01")
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        row = LetterboxdImport.objects.create(user=member)
        ratings = (
            "Date,Name,Year,Letterboxd URI,Rating\n"
            "2023-10-01,Ratings Only Film,1990,https://boxd.it/x,4\n"
        )

        run_import(row.pk, _zip({"ratings.csv": ratings}))

        # Letterboxd knew a rating but not a date — it comes in as "seen, but I
        # don't remember when" rather than pretending it was watched today.
        uf = UserFilm.objects.get(user=member, film=film)
        assert uf.watch_date is None
        assert uf.log_date is not None

    def test_a_custom_rating_map_is_applied(self, member, monkeypatch):
        film = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        row = LetterboxdImport.objects.create(user=member)

        run_import(row.pk, _zip({"diary.csv": DIARY}), rating_map={"5.0": 0.42})

        uf = UserFilm.objects.get(user=member, film=film)
        assert uf.rating == Decimal("0.42")

    def test_an_already_rated_film_keeps_its_rating_and_is_reported(
        self, member, monkeypatch
    ):
        """A film already rated here is a real disagreement, and by default
        CineBrats wins. Its watch date is blank though, and a blank is not a
        disagreement — the export fills it (see TestImportOptions), which is
        why this row counts as imported rather than skipped."""
        film = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        existing = UserFilmFactory(user=member, film=film, rating=Decimal("0.20"))
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        row = LetterboxdImport.objects.create(user=member)

        run_import(row.pk, _zip({"diary.csv": DIARY}))

        existing.refresh_from_db()
        assert existing.rating == Decimal("0.20")  # untouched — CineBrats wins
        assert existing.watch_date.isoformat() == "2008-09-04"  # blank, so filled

    def test_a_film_with_nothing_left_to_add_is_skipped_and_reported(
        self, member, monkeypatch
    ):
        film = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        UserFilmFactory(user=member, film=film, rating=Decimal("0.20"))
        UserFilm.objects.filter(user=member, film=film).update(
            watch_date=timezone.now().date()
        )
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        row = LetterboxdImport.objects.create(user=member)

        run_import(row.pk, _zip({"diary.csv": DIARY}))

        row.refresh_from_db()
        assert row.imported == 0
        assert row.skipped == 1
        assert row.skipped_rows[0]["title"] == "A Clockwork Orange"
        assert row.skipped_rows[0]["letterboxd_rating"] == 5.0
        assert row.skipped_rows[0]["reason"] == "already_logged"

    def test_unresolved_films_are_counted_but_do_not_fail_the_run(
        self, member, monkeypatch
    ):
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: None)
        row = LetterboxdImport.objects.create(user=member)

        run_import(row.pk, _zip({"diary.csv": DIARY}))

        row.refresh_from_db()
        assert row.status == LetterboxdImport.Status.COMPLETED
        assert row.unresolved == 1
        assert row.imported == 0

    def test_a_bad_export_marks_the_row_failed_with_a_message(self, member):
        row = LetterboxdImport.objects.create(user=member)
        run_import(row.pk, b"not a zip")
        row.refresh_from_db()
        assert row.status == LetterboxdImport.Status.FAILED
        assert row.error

    def test_an_unrated_watched_film_is_imported_with_no_rating(
        self, member, monkeypatch
    ):
        film = FilmFactory(title="In the Mood for Love", release_date="2000-05-16")
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        row = LetterboxdImport.objects.create(user=member)

        run_import(
            row.pk,
            _zip(
                {
                    "watched.csv": WATCHED.replace(
                        "A Clockwork Orange,1971,https://boxd.it/two\n", ""
                    )
                }
            ),
        )

        row.refresh_from_db()
        uf = UserFilm.objects.get(user=member, film=film)
        assert uf.rating is None
        assert row.no_rating == 1
        assert row.imported == 1  # imported anyway — just with no rating
        assert row.skipped_rows[0]["reason"] == "no_rating"

    def test_a_letterboxd_list_becomes_a_ranked_track_in_order(
        self, member, monkeypatch
    ):
        film_a = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        film_b = FilmFactory(title="In the Mood for Love", release_date="2000-05-16")
        films = {
            ("a clockwork orange", 1971): film_a,
            ("in the mood for love", 2000): film_b,
        }
        monkeypatch.setattr(
            "accounts.letterboxd.resolve_film",
            lambda t, y: films.get((t.lower(), y)),
        )
        row = LetterboxdImport.objects.create(user=member)

        run_import(
            row.pk,
            _zip({"watched.csv": WATCHED_MIN, "lists/my-favorites.csv": LIST_ONE}),
        )

        row.refresh_from_db()
        assert row.status == LetterboxdImport.Status.COMPLETED
        assert row.lists_total == 1
        assert row.lists_imported == 1
        track = Track.objects.get(user=member, title="My Favorites")
        assert track.is_ranked is True
        assert track.description == "A short description, with a comma"
        entries = list(TrackFilm.objects.filter(track=track).order_by("position"))
        assert [e.film for e in entries] == [film_a, film_b]

    def test_reimporting_the_same_list_reuses_the_existing_track(
        self, member, monkeypatch
    ):
        film_a = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        film_b = FilmFactory(title="In the Mood for Love", release_date="2000-05-16")
        films = {
            ("a clockwork orange", 1971): film_a,
            ("in the mood for love", 2000): film_b,
        }
        monkeypatch.setattr(
            "accounts.letterboxd.resolve_film",
            lambda t, y: films.get((t.lower(), y)),
        )
        zip_bytes = _zip(
            {"watched.csv": WATCHED_MIN, "lists/my-favorites.csv": LIST_ONE}
        )
        row1 = LetterboxdImport.objects.create(user=member)
        run_import(row1.pk, zip_bytes)

        row2 = LetterboxdImport.objects.create(user=member)
        run_import(row2.pk, zip_bytes)

        assert Track.objects.filter(user=member, title="My Favorites").count() == 1
        track = Track.objects.get(user=member, title="My Favorites")
        assert TrackFilm.objects.filter(track=track).count() == 2

    def test_hitting_the_track_cap_stops_further_lists_without_failing_the_import(
        self, member, monkeypatch
    ):
        monkeypatch.setattr("tracks.services._max_tracks_per_user", lambda: 0)
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: None)
        row = LetterboxdImport.objects.create(user=member)

        run_import(
            row.pk,
            _zip({"watched.csv": WATCHED_MIN, "lists/my-favorites.csv": LIST_ONE}),
        )

        row.refresh_from_db()
        assert row.status == LetterboxdImport.Status.COMPLETED
        assert row.lists_total == 1
        assert row.lists_imported == 0
        assert Track.objects.filter(user=member).count() == 0


@pytest.mark.django_db
class TestLetterboxdImportViews:
    def test_start_requires_login(self, anon_client):
        resp = anon_client.post(
            "/settings/letterboxd/import/", {"file": _zip({"diary.csv": DIARY})}
        )
        assert resp.status_code in (302, 401, 403)

    def test_start_rejects_a_missing_file(self, member_client):
        resp = member_client.post("/settings/letterboxd/import/")
        assert resp.status_code == 400
        assert resp.json()["ok"] is False

    def test_start_rejects_a_bad_zip(self, member_client):
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = SimpleUploadedFile(
            "export.zip", b"not a zip", content_type="application/zip"
        )
        resp = member_client.post("/settings/letterboxd/import/", {"file": upload})
        assert resp.status_code == 400
        assert resp.json()["ok"] is False

    def test_start_kicks_off_a_thread_and_returns_an_import_id(
        self, member_client, monkeypatch
    ):
        from django.core.files.uploadedfile import SimpleUploadedFile

        class _FakeThread:
            def __init__(self, target, args, daemon):
                pass

            def start(self):
                pass

        monkeypatch.setattr("threading.Thread", _FakeThread)
        upload = SimpleUploadedFile(
            "export.zip", _zip({"diary.csv": DIARY}), content_type="application/zip"
        )
        resp = member_client.post("/settings/letterboxd/import/", {"file": upload})
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert LetterboxdImport.objects.filter(pk=body["import_id"]).exists()

    def test_a_submitted_rating_map_is_normalized_and_used(
        self, member_client, monkeypatch
    ):
        from django.core.files.uploadedfile import SimpleUploadedFile

        captured = {}

        def _fake_start_import(user, zip_bytes, rating_map=None, options=None):
            captured["rating_map"] = rating_map
            captured["options"] = options
            return LetterboxdImport.objects.create(user=user)

        monkeypatch.setattr("accounts.letterboxd.start_import", _fake_start_import)
        upload = SimpleUploadedFile(
            "export.zip", _zip({"diary.csv": DIARY}), content_type="application/zip"
        )
        resp = member_client.post(
            "/settings/letterboxd/import/",
            {"file": upload, "rating_map": '{"5.0": 0.77}'},
        )
        assert resp.status_code == 200
        assert captured["rating_map"]["5.0"] == 0.77
        assert captured["rating_map"]["1.0"] == DEFAULT_RATING_MAP["1.0"]
        # No options posted (the onboarding wizard never sends them) — the view
        # still hands the importer a full, defaulted set.
        assert captured["options"]["films"] is True
        assert captured["options"]["conflict_ratings"] == "keep"

    def test_a_running_import_blocks_a_second_start(self, member, member_client):
        LetterboxdImport.objects.create(
            user=member, status=LetterboxdImport.Status.RUNNING
        )
        resp = member_client.post(
            "/settings/letterboxd/import/", {"file": _zip({"diary.csv": DIARY})}
        )
        assert resp.status_code == 409

    def test_status_is_owner_scoped(self, member, member_client, staff_client):
        row = LetterboxdImport.objects.create(user=member, imported=3)
        assert (
            member_client.get(f"/settings/letterboxd/import/{row.pk}/status/").json()[
                "imported"
            ]
            == 3
        )
        assert (
            staff_client.get(
                f"/settings/letterboxd/import/{row.pk}/status/"
            ).status_code
            == 404
        )

    def test_report_csv_lists_the_conflicts_with_a_reason(self, member, member_client):
        row = LetterboxdImport.objects.create(
            user=member,
            skipped_rows=[
                {
                    "title": "A Clockwork Orange",
                    "year": 1971,
                    "letterboxd_rating": 5.0,
                    "letterboxd_watched_date": "2008-09-04",
                    "reason": "already_logged",
                },
                {
                    "title": "In the Mood for Love",
                    "year": 2000,
                    "letterboxd_rating": None,
                    "letterboxd_watched_date": "",
                    "reason": "no_rating",
                },
            ],
        )
        resp = member_client.get(f"/settings/letterboxd/import/{row.pk}/report.csv")
        assert resp.status_code == 200
        body = resp.content.decode()
        assert "A Clockwork Orange" in body
        assert "Already logged on CineBrats" in body
        assert "Imported with no rating" in body
        assert resp["Content-Type"] == "text/csv"


class TestImportOptions:
    """What the export is allowed to bring over, and who wins a disagreement.

    The defaults are the whole export with nothing here overwritten, so the
    onboarding wizard — which never sends options — keeps its old behaviour.
    """

    def test_defaults_bring_everything_and_overwrite_nothing(self):
        from accounts.letterboxd import DEFAULT_IMPORT_OPTIONS, normalize_import_options

        opts = normalize_import_options(None)
        assert opts == DEFAULT_IMPORT_OPTIONS
        assert opts["films"] and opts["watch_dates"] and opts["lists"]
        assert opts["conflict_ratings"] == "keep"
        assert opts["list_titles"] is None

    def test_junk_from_the_client_never_gets_through(self):
        from accounts.letterboxd import normalize_import_options

        opts = normalize_import_options(
            '{"films": "yes", "conflict_ratings": "whatever", "nope": 1}'
        )
        assert opts["films"] is True  # a truthy string is still just "on"
        assert opts["conflict_ratings"] == "keep"  # an unknown policy is refused
        assert "nope" not in opts

    def test_a_blank_value_here_is_filled_even_when_keeping(self, member, monkeypatch):
        """Keeping is about CONFLICTS. An export supplying a rating the member
        never gave here is new information, not a disagreement."""
        film = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        UserFilmFactory(user=member, film=film, rating=None)
        UserFilm.objects.filter(user=member, film=film).update(watch_date=None)
        row = LetterboxdImport.objects.create(user=member)

        run_import(row.pk, _zip({"diary.csv": DIARY}))  # defaults: keep

        uf = UserFilm.objects.get(user=member, film=film)
        assert uf.rating == Decimal("1.00")
        assert uf.watch_date.isoformat() == "2008-09-04"

    def test_keeping_leaves_a_real_disagreement_alone(self, member, monkeypatch):
        film = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        UserFilmFactory(user=member, film=film, rating=Decimal("0.20"))
        UserFilm.objects.filter(user=member, film=film).update(
            watch_date=timezone.now().date()
        )
        mine = UserFilm.objects.get(user=member, film=film).watch_date
        row = LetterboxdImport.objects.create(user=member)

        run_import(row.pk, _zip({"diary.csv": DIARY}))

        uf = UserFilm.objects.get(user=member, film=film)
        assert uf.rating == Decimal("0.20")
        assert uf.watch_date == mine
        row.refresh_from_db()
        assert row.skipped == 1

    def test_letting_letterboxd_win_overwrites_both(self, member, monkeypatch):
        film = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        UserFilmFactory(user=member, film=film, rating=Decimal("0.20"))
        UserFilm.objects.filter(user=member, film=film).update(
            watch_date=timezone.now().date()
        )
        row = LetterboxdImport.objects.create(user=member)

        run_import(
            row.pk,
            _zip({"diary.csv": DIARY}),
            options={
                "conflict_ratings": "letterboxd",
                "conflict_watch_dates": "letterboxd",
            },
        )

        uf = UserFilm.objects.get(user=member, film=film)
        assert uf.rating == Decimal("1.00")
        assert uf.watch_date.isoformat() == "2008-09-04"
        row.refresh_from_db()
        assert row.imported == 1

    def test_watch_dates_can_be_left_behind(self, member, monkeypatch):
        film = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        row = LetterboxdImport.objects.create(user=member)

        run_import(row.pk, _zip({"diary.csv": DIARY}), options={"watch_dates": False})

        uf = UserFilm.objects.get(user=member, film=film)
        assert uf.rating == Decimal("1.00")  # the film still came over
        assert uf.watch_date is None  # "seen, but I don't remember when"

    def test_films_can_be_left_behind_entirely(self, member, monkeypatch):
        film = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        row = LetterboxdImport.objects.create(user=member)

        run_import(row.pk, _zip({"diary.csv": DIARY}), options={"films": False})

        assert not UserFilm.objects.filter(user=member, film=film).exists()
        row.refresh_from_db()
        assert row.status == LetterboxdImport.Status.COMPLETED


class TestListImportOptions:
    """Which lists come over, and what happens to a Track that already exists."""

    LISTS = (
        "Date,Name,Tags,URL,Description\n"
        "2024-01-01,Noirs,,https://boxd.it/l1,Dark ones\n"
        "\n"
        "Position,Name,Year,URL\n"
        "1,A Clockwork Orange,1971,https://boxd.it/one\n"
    )

    def _zip_with_lists(self, *names):
        files = {"diary.csv": DIARY}
        for n in names:
            files[f"lists/{n}.csv"] = self.LISTS.replace("Noirs", n)
        return _zip(files)

    def test_only_the_chosen_lists_come_over(self, member, monkeypatch):
        film = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        row = LetterboxdImport.objects.create(user=member)

        run_import(
            row.pk,
            self._zip_with_lists("Noirs", "Westerns"),
            options={"list_titles": ["Noirs"]},
        )

        titles = set(Track.objects.filter(user=member).values_list("title", flat=True))
        assert "Noirs" in titles
        assert "Westerns" not in titles

    def test_lists_can_be_left_behind_entirely(self, member, monkeypatch):
        film = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: film)
        row = LetterboxdImport.objects.create(user=member)

        run_import(row.pk, self._zip_with_lists("Noirs"), options={"lists": False})

        assert not Track.objects.filter(user=member).exists()

    def test_a_list_only_ever_adds_to_an_existing_track(self, member, monkeypatch):
        """An import never removes a film the member put in a Track themselves —
        there is no "Letterboxd wins" for lists."""
        from tracks.services import add_film, create_track

        mine = FilmFactory(title="Only Mine")
        lb = FilmFactory(title="A Clockwork Orange", release_date="1971-12-19")
        track = create_track(member, "Noirs")
        add_film(track, film=mine)
        monkeypatch.setattr("accounts.letterboxd.resolve_film", lambda t, y: lb)
        row = LetterboxdImport.objects.create(user=member)

        run_import(row.pk, self._zip_with_lists("Noirs"))

        films = set(
            TrackFilm.objects.filter(track=track).values_list("film_id", flat=True)
        )
        assert films == {mine.pk, lb.pk}  # the export is added, mine survives


class TestRealListFileShape:
    """A real Letterboxd list file, not the simplified fixture the other tests
    use. Both of these dropped data silently against a genuine export."""

    BANNER = "Letterboxd list export v7\n"
    META = (
        "Date,Name,Tags,URL,Description\n"
        "2025-09-17,To Watch with Kids,,https://boxd.it/OQlQM,\n"
    )
    FILMS = (
        "\nPosition,Name,Year,URL,Description\n"
        "1,Flow,2024,https://boxd.it/v1Ei,\n"
        "2,Rush Hour,1998,https://boxd.it/27pU,\n"
    )

    def test_the_version_banner_does_not_swallow_the_header(self):
        """Left in place it becomes the CSV header, every lookup misses, and
        the list is dropped without a word."""
        from accounts.letterboxd import _parse_one_list

        parsed = _parse_one_list(self.BANNER + self.META + self.FILMS)
        assert parsed is not None, "the banner must not make the list unparseable"
        assert parsed["title"] == "To Watch with Kids"
        assert [f["title"] for f in parsed["films"]] == ["Flow", "Rush Hour"]

    def test_a_description_containing_a_blank_line_keeps_its_films(self):
        """The list's own Description is a quoted field that may contain blank
        lines. Splitting the file on the first one cut the largest list in a
        real export in half and returned zero films."""
        from accounts.letterboxd import _parse_one_list

        meta = (
            "Date,Name,Tags,URL,Description\n"
            '2023-10-01,Top 100,,https://boxd.it/ps3tM,"First paragraph.\n'
            "\n"
            'Second paragraph, after a blank line."\n'
        )
        parsed = _parse_one_list(self.BANNER + meta + self.FILMS)
        assert parsed is not None
        assert parsed["title"] == "Top 100"
        assert [f["title"] for f in parsed["films"]] == ["Flow", "Rush Hour"]
        assert "Second paragraph" in parsed["description"]

    def test_a_list_with_no_films_still_parses(self):
        from accounts.letterboxd import _parse_one_list

        parsed = _parse_one_list(self.BANNER + self.META)
        assert parsed is not None
        assert parsed["films"] == []

    def test_the_simplified_shape_without_a_banner_still_works(self):
        """The older fixtures have no banner; both shapes must parse."""
        from accounts.letterboxd import _parse_one_list

        parsed = _parse_one_list(self.META + self.FILMS)
        assert parsed is not None
        assert len(parsed["films"]) == 2
