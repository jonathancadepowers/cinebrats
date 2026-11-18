"""A film's TMDB backdrops: which ones are kept, when the Watch Guide shows its
row of stills, and how existing canon films get theirs."""

import datetime
from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.urls import reverse

from catalog import tmdb
from catalog.models import BACKDROP_ROW, Film
from tests.factories import CollectionFilmFactory, FilmFactory, UserFactory

pytestmark = pytest.mark.django_db


def _img(path, *, lang=None, aspect=1.778, width=1920, avg=5.0, votes=1):
    return {
        "file_path": path,
        "iso_639_1": lang,
        "aspect_ratio": aspect,
        "width": width,
        "height": int(width / aspect),
        "vote_average": avg,
        "vote_count": votes,
    }


def _payload(tmdb_id=1040, backdrops=None):
    return {
        "id": tmdb_id,
        "title": "The Leopard",
        "original_title": "Il gattopardo",
        "release_date": "1963-03-27",
        "poster_path": "/poster.jpg",
        "overview": "A prince watches his world end.",
        "production_countries": [{"name": "Italy"}],
        "credits": {"crew": [{"job": "Director", "name": "Luchino Visconti"}]},
        "external_ids": {},
        "images": {"backdrops": backdrops if backdrops is not None else []},
    }


class TestWhichBackdropsAreKept:
    def test_only_text_free_ones_and_the_best_rated_first(self):
        images = {
            "backdrops": [
                _img("/low.jpg", avg=4.0, votes=9),
                _img("/titled.jpg", lang="en", avg=9.9, votes=99),
                _img("/top.jpg", avg=8.0, votes=3),
                _img("/mid.jpg", avg=6.0, votes=3),
                _img("/mid-more-votes.jpg", avg=6.0, votes=7),
            ]
        }
        assert tmdb.pick_backdrops(images) == [
            "/top.jpg",
            "/mid-more-votes.jpg",
            "/mid.jpg",
            "/low.jpg",
        ]

    def test_mis_shaped_and_small_images_are_left_out(self):
        images = {
            "backdrops": [
                _img("/ok.jpg"),
                _img("/square.jpg", aspect=1.0),
                _img("/ribbon.jpg", aspect=2.6),
                _img("/tiny.jpg", width=640),
            ]
        }
        assert tmdb.pick_backdrops(images) == ["/ok.jpg"]

    def test_it_keeps_a_bounded_number_and_no_duplicates(self):
        many = [_img(f"/{i}.jpg", avg=10 - i * 0.1) for i in range(20)]
        many.append(_img("/0.jpg", avg=1))
        kept = tmdb.pick_backdrops({"backdrops": many})
        assert len(kept) == tmdb._BACKDROPS_KEPT
        assert kept[0] == "/0.jpg"
        assert len(set(kept)) == len(kept)

    @pytest.mark.parametrize(
        "junk",
        [
            None,
            {},
            {"backdrops": None},
            {"backdrops": ["x", 3, None]},
            {"backdrops": [{"file_path": None}, {"file_path": "no-slash.jpg"}]},
            {
                "backdrops": [
                    {"file_path": "/a.jpg", "aspect_ratio": "wide", "width": 1920}
                ]
            },
        ],
    )
    def test_a_malformed_block_yields_none_and_never_raises(self, junk):
        assert tmdb.pick_backdrops(junk) == []


class TestSyncingAFilm:
    def test_it_asks_for_text_free_images_on_the_same_call_and_stores_them(self):
        stills = [_img(f"/s{i}.jpg", avg=9 - i) for i in range(5)]
        with (
            patch("catalog.tmdb._get", return_value=_payload(backdrops=stills)) as m,
            patch("catalog.tmdb.wikidata.rotten_tomatoes_slug", return_value=""),
        ):
            film, created = tmdb.sync_film(1040)

        assert created is True
        m.assert_called_once()
        assert "images" in m.call_args.kwargs["append_to_response"]
        assert m.call_args.kwargs["include_image_language"] == "null"
        assert film.backdrops == [f"/s{i}.jpg" for i in range(5)]

    def test_a_film_with_none_stores_an_empty_list_not_null(self):
        with (
            patch("catalog.tmdb._get", return_value=_payload(backdrops=[])),
            patch("catalog.tmdb.wikidata.rotten_tomatoes_slug", return_value=""),
        ):
            film, _ = tmdb.sync_film(1040)
        assert film.backdrops == []

    def test_a_reply_with_no_images_block_leaves_existing_stills_alone(self):
        film = FilmFactory(tmdb_id=1040, backdrops=["/kept.jpg"])
        payload = _payload()
        del payload["images"]
        with (
            patch("catalog.tmdb._get", return_value=payload),
            patch("catalog.tmdb.wikidata.rotten_tomatoes_slug", return_value=""),
        ):
            tmdb.sync_film(1040)
        film.refresh_from_db()
        assert film.backdrops == ["/kept.jpg"]
        assert film.title == "The Leopard"

    def test_a_film_never_synced_since_reads_as_never_asked(self):
        assert FilmFactory().backdrops is None


class TestTheRowOfStills:
    def _guide(self, client, film):
        client.force_login(UserFactory())
        CollectionFilmFactory(film=film)
        url = reverse("watch_guide_fragment", args=[film.tmdb_id])
        return client.get(url).json()["html"]

    @pytest.mark.parametrize("stored", [BACKDROP_ROW, BACKDROP_ROW + 3])
    def test_a_film_with_enough_shows_exactly_one_full_row(self, client, stored):
        film = FilmFactory(
            title="The Leopard",
            release_date=datetime.date(1963, 3, 27),
            overview="A prince watches his world end.",
            backdrops=[f"/s{i}.jpg" for i in range(stored)],
        )
        html = self._guide(client, film)
        row = html.split('class="wgstills"')[1].split("</div>")[0]
        # The four in the row; any others ride along as spares, not as images.
        assert row.count("<img") == BACKDROP_ROW
        assert (
            f"/s{BACKDROP_ROW - 1}.jpg" in row.split("data-spares")[1].split(">", 1)[1]
        )
        spares = row.split('data-spares="')[1].split('"')[0].split()
        assert len(spares) == stored - BACKDROP_ROW
        assert 'role="img"' in row
        # The stills open the page: above the chip, the title and all the rest.
        assert (
            html.index('class="wgstills"')
            < html.index('class="pagetag"')
            < html.index('class="coll__title"')
            < html.index('class="coll__meta"')
            < html.index('class="wguide__desc"')
            < html.index('data-wg-section="case"')
        )
        # Black and white at rest, colour under the pointer.
        assert ".wgstills__img:hover{filter:none}" in html
        assert "filter:grayscale(1)" in html

        assert html.count('class="wgstills__img"') == BACKDROP_ROW
        for i in range(BACKDROP_ROW):
            assert f"https://image.tmdb.org/t/p/w780/s{i}.jpg" in html
        assert 'loading="lazy"' in html

    @pytest.mark.parametrize(
        "backdrops", [None, [], ["/a.jpg"], ["/a.jpg", "/b.jpg", "/c.jpg"]]
    )
    def test_a_film_that_cannot_fill_the_row_shows_no_row(self, client, backdrops):
        html = self._guide(client, FilmFactory(backdrops=backdrops))
        assert 'class="wgstills"' not in html
        assert "wgstills__img" not in html.split("</style>")[-1]

    @pytest.mark.parametrize(
        "junk",
        [
            "/a.jpg",
            7,
            {"a": 1},
            [1, 2, 3, 4],
            ["a", "b", "c", "d"],
            ["//evil.example/a.jpg"] * 4,
            ["/a.jpg?x=1", "/b.jpg", "/c.jpg", "/d.jpg"],
            ["/../a.jpg", "/b.jpg", "/c.jpg", "/d.jpg"],
            ["/a b.jpg", "/b.jpg", "/c.jpg", "/d.jpg"],
        ],
    )
    def test_hand_edited_junk_shows_no_row_and_no_error(self, client, junk):
        film = FilmFactory(backdrops=junk)
        assert film.backdrop_row == []
        assert 'class="wgstills"' not in self._guide(client, film)


class TestBackfillingTheCanon:
    def _sync(self, calls):
        def fake(tmdb_id):
            calls.append(tmdb_id)
            film = Film.objects.get(tmdb_id=tmdb_id)
            film.backdrops = ["/x.jpg"]
            film.save(update_fields=["backdrops"])
            return film, False

        return fake

    def test_missing_backdrops_takes_canon_films_never_asked_and_no_others(self):
        todo = FilmFactory()
        CollectionFilmFactory(film=todo)
        CollectionFilmFactory(film=todo)  # in two collections: still once
        asked = FilmFactory(backdrops=[])
        CollectionFilmFactory(film=asked)
        has = FilmFactory(backdrops=["/a.jpg"])
        CollectionFilmFactory(film=has)
        FilmFactory()  # outside the canon
        orphan = FilmFactory(orphaned_via_campaign=True)
        CollectionFilmFactory(film=orphan)

        calls = []
        with (
            patch("catalog.tmdb.sync_film", side_effect=self._sync(calls)),
            patch("catalog.management.commands.refresh_tmdb._DELAY_SECONDS", 0),
        ):
            call_command("refresh_tmdb", "--missing-backdrops", stdout=StringIO())
            first = list(calls)
            call_command("refresh_tmdb", "--missing-backdrops", stdout=StringIO())

        assert first == [todo.tmdb_id]
        assert calls == first  # a second run finds nothing left

    def test_film_resyncs_exactly_the_named_film_and_reports_its_count(self):
        named, other = FilmFactory(title="The Leopard"), FilmFactory()
        calls, out = [], StringIO()
        with (
            patch("catalog.tmdb.sync_film", side_effect=self._sync(calls)),
            patch("catalog.management.commands.refresh_tmdb._DELAY_SECONDS", 0),
        ):
            call_command("refresh_tmdb", "--film", str(named.tmdb_id), stdout=out)

        assert calls == [named.tmdb_id]
        assert other.tmdb_id not in calls
        assert "The Leopard: 1 backdrop(s) kept" in out.getvalue()

    def test_limit_caps_the_backfill(self):
        for _ in range(3):
            CollectionFilmFactory(film=FilmFactory())
        calls = []
        with (
            patch("catalog.tmdb.sync_film", side_effect=self._sync(calls)),
            patch("catalog.management.commands.refresh_tmdb._DELAY_SECONDS", 0),
        ):
            call_command(
                "refresh_tmdb", "--missing-backdrops", "--limit", "2", stdout=StringIO()
            )
        assert len(calls) == 2


class TestTheSyncKeepsWhatItCouldNotCheck:
    def _film(self):
        return FilmFactory(tmdb_id=1040, rt_slug="m/the_leopard")

    @pytest.mark.parametrize(
        ("answer", "kept"),
        [(None, "m/the_leopard"), ("", None), ("m/il_gattopardo", "m/il_gattopardo")],
    )
    def test_a_failed_wikidata_lookup_does_not_wipe_the_reviews_link(
        self, answer, kept
    ):
        """REGRESSION: the lookup returned "" for a timeout as for "no slug", so
        re-syncing a thousand films for their images could blank the Rotten
        Tomatoes link of any whose lookup was throttled."""
        film = self._film()
        with (
            patch("catalog.tmdb._get", return_value=_payload()),
            patch("catalog.tmdb.wikidata.rotten_tomatoes_slug", return_value=answer),
        ):
            tmdb.sync_film(1040)
        film.refresh_from_db()
        assert film.rt_slug == kept

    @pytest.mark.parametrize(
        ("reply", "expected"),
        [
            (
                b'{"claims": {"P1258": [{"mainsnak": {"datavalue": {"value": "m/x"}}}]}}',
                "m/x",
            ),
            (b'{"claims": {}}', ""),
            (b'{"error": {"code": "ratelimited"}}', None),
            (b"not json", None),
            (b"[]", None),
        ],
    )
    def test_the_lookup_tells_no_slug_from_could_not_find_out(self, reply, expected):
        from catalog import wikidata

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return reply

        with patch("catalog.wikidata.urllib.request.urlopen", return_value=_Resp()):
            assert wikidata.rotten_tomatoes_slug("Q1") == expected

    def test_a_throttled_or_dropped_lookup_is_could_not_find_out(self):
        import urllib.error

        from catalog import wikidata

        for exc in (
            urllib.error.HTTPError("u", 429, "Too Many", {}, None),
            TimeoutError(),
            ConnectionResetError(),
        ):
            with patch("catalog.wikidata.urllib.request.urlopen", side_effect=exc):
                assert wikidata.rotten_tomatoes_slug("Q1") is None
        assert wikidata.rotten_tomatoes_slug("") == ""


class TestTheBackfillsEdges:
    def test_a_film_that_keeps_failing_cannot_use_up_the_limit(self):
        from ops.models import Log

        dead, good = FilmFactory(), FilmFactory()
        assert dead.tmdb_id < good.tmdb_id
        for f in (dead, good):
            CollectionFilmFactory(film=f)

        def fake(tmdb_id):
            if tmdb_id == dead.tmdb_id:
                raise tmdb.TMDBError("HTTP 404")
            film = Film.objects.get(tmdb_id=tmdb_id)
            film.backdrops = ["/x.jpg"]
            film.save(update_fields=["backdrops"])
            return film, False

        with (
            patch("catalog.tmdb.sync_film", side_effect=fake),
            patch("catalog.management.commands.refresh_tmdb._DELAY_SECONDS", 0),
        ):
            call_command(
                "refresh_tmdb",
                "--missing-backdrops",
                "--limit",
                "1",
                stdout=StringIO(),
                stderr=StringIO(),
            )
        good.refresh_from_db()
        assert good.backdrops == ["/x.jpg"]
        log = Log.objects.filter(source="refresh_tmdb").latest("created_at")
        assert log.result == Log.Result.WARNING
        assert str(dead.tmdb_id) in log.message

    def test_a_named_film_we_do_not_hold_is_reported_and_never_ingested(self):
        from ops.models import Log

        held = FilmFactory()
        calls, err = [], StringIO()

        def fake(tmdb_id):
            calls.append(tmdb_id)
            return Film.objects.get(tmdb_id=tmdb_id), False

        with (
            patch("catalog.tmdb.sync_film", side_effect=fake),
            patch("catalog.management.commands.refresh_tmdb._DELAY_SECONDS", 0),
        ):
            call_command(
                "refresh_tmdb",
                "--film",
                str(held.tmdb_id),
                "--film",
                "424242",
                stdout=StringIO(),
                stderr=err,
            )
        assert calls == [held.tmdb_id]
        assert "424242" in err.getvalue()
        assert not Film.objects.filter(tmdb_id=424242).exists()
        log = Log.objects.filter(source="refresh_tmdb").latest("created_at")
        assert log.result == Log.Result.WARNING
        assert "424242" in log.message

    def test_only_unheld_ids_is_a_warning_not_a_success(self):
        from ops.models import Log

        with patch("catalog.tmdb.sync_film") as m:
            call_command(
                "refresh_tmdb", "--film", "424242", stdout=StringIO(), stderr=StringIO()
            )
        m.assert_not_called()
        log = Log.objects.filter(source="refresh_tmdb").latest("created_at")
        assert log.result == Log.Result.WARNING

    def test_the_two_modes_cannot_be_combined(self):
        from django.core.management.base import CommandError

        with pytest.raises(CommandError, match="separate modes"):
            call_command("refresh_tmdb", "--film", "1", "--missing-backdrops")
