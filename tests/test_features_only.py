"""The canon holds feature films only: a film's running time is kept, a short
is refused at every way into a collection, and one command says whether the
canon still holds a short or a film with no Watch Guide."""

from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse

from ai import pipeline
from ai.models import Orchestration
from catalog import tmdb
from catalog import views as catalog_views
from catalog.models import (
    FEATURE_MINUTES,
    CollectionFilm,
    Film,
    ShortFilmError,
    WatchGuide,
    WatchGuideDecline,
)
from scoring.models import ScoreEvent
from scoring.mutations import add_membership
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
)

pytestmark = pytest.mark.django_db

SHORT = FEATURE_MINUTES - 1


def _payload(tmdb_id=1040, **over):
    data = {
        "id": tmdb_id,
        "title": "The Leopard",
        "original_title": "Il gattopardo",
        "release_date": "1963-03-27",
        "poster_path": "/poster.jpg",
        "overview": "A prince watches his world end.",
        "production_countries": [{"name": "Italy"}],
        "credits": {"crew": [{"job": "Director", "name": "Luchino Visconti"}]},
        "external_ids": {},
        "runtime": 186,
    }
    data.update(over)
    return data


def _sync(payload):
    with (
        patch("catalog.tmdb._get", return_value=payload),
        patch("catalog.tmdb.wikidata.rotten_tomatoes_slug", return_value=""),
    ):
        return tmdb.sync_film(payload["id"])


def _guide(film):
    point = [{"lead": "A claim.", "text": "Its support."}]
    return WatchGuide.objects.create(film=film, case=point, briefing=point)


class TestARunningTimeIsKept:
    def test_syncing_a_film_stores_its_running_time(self):
        film, _created = _sync(_payload())
        assert film.runtime == 186

    @pytest.mark.parametrize("answer", [None, 0])
    def test_a_reply_with_no_running_time_leaves_the_stored_one_alone(self, answer):
        _sync(_payload())
        film, _created = _sync(_payload(runtime=answer))
        assert film.runtime == 186

    def test_a_film_tmdb_has_no_running_time_for_stays_unknown(self):
        film, _created = _sync(_payload(runtime=None))
        assert film.runtime is None


class TestWhatCountsAsAShort:
    @pytest.mark.parametrize(
        "minutes, short",
        [(6, True), (SHORT, True), (FEATURE_MINUTES, False), (186, False)],
    )
    def test_the_line_is_the_feature_length(self, minutes, short):
        assert FilmFactory(runtime=minutes).is_short is short

    def test_an_unknown_running_time_is_not_evidence_of_a_short(self):
        assert FilmFactory(runtime=None).is_short is False

    def test_the_search_filter_and_the_canon_share_one_line(self):
        assert catalog_views._FEATURE_MINUTES == FEATURE_MINUTES


class TestAShortIsRefusedAtTheDoor:
    def test_a_membership_cannot_be_created_for_one(self):
        short = FilmFactory(title="La Jetée", runtime=29)
        with pytest.raises(ShortFilmError, match="29 minutes"):
            CollectionFilmFactory(film=short)
        assert not CollectionFilm.objects.filter(film=short).exists()
        short.refresh_from_db()
        assert short.ever_in_canon is False

    def test_the_scoring_service_refuses_and_writes_no_event(self):
        short, collection = FilmFactory(runtime=12), CollectionFactory()
        with pytest.raises(ShortFilmError):
            add_membership(collection, short)
        assert not CollectionFilm.objects.filter(film=short).exists()
        assert not ScoreEvent.objects.exists()

    def test_a_feature_and_a_film_of_unknown_length_go_in(self):
        collection = CollectionFactory()
        add_membership(collection, FilmFactory(runtime=FEATURE_MINUTES))
        add_membership(collection, FilmFactory(runtime=None))
        assert CollectionFilm.objects.filter(collection=collection).count() == 2

    def test_a_membership_already_there_can_still_be_saved(self):
        # The door is for coming in. A film found to be a short later is the
        # check command's business, and its membership must stay editable
        # until an editor removes it.
        link = CollectionFilmFactory()
        Film.objects.filter(pk=link.film_id).update(runtime=12)
        link.refresh_from_db()
        link.justification = "Edited."
        link.save()
        assert CollectionFilm.objects.get(pk=link.pk).justification == "Edited."


def _run_build(wanted):
    """Build a collection from ``wanted`` — a list of ``(title, film)``."""
    lens = LensFactory(slug="lists", name="Lists")
    orch = Orchestration.objects.create(
        kind=Orchestration.Kind.COLLECTION_BUILD,
        lens=lens,
        description="x",
        status=Orchestration.Status.PENDING,
        progress=[
            {"key": k, "label": lbl, "state": "pending", "detail": ""}
            for k, lbl in pipeline.MANUAL_STEPS
        ],
    )
    by_title = dict(wanted)
    synth = {
        "short_description": "Short.",
        "description": "<p>Body</p>",
        "films": [{"title": t, "year": 1960} for t, _f in wanted],
        "sources": [],
    }
    with (
        patch(
            "ai.pipeline._resolve_film",
            side_effect=lambda fw: (by_title[fw["title"]], True),
        ),
        patch("ai.pipeline._write_watch_guides", return_value={}),
    ):
        pipeline._resolve_and_create(orch, lens, "A New List", synth)
    orch.refresh_from_db()
    return orch


class TestABuildLeavesShortsOut:
    def test_the_collection_is_made_without_them_and_the_summary_says_so(
        self, staff_client
    ):
        feature = FilmFactory(title="Heat", runtime=170)
        short = FilmFactory(title="Bolero", runtime=6)
        orch = _run_build([("Heat", feature), ("Bolero", short)])

        assert orch.status == Orchestration.Status.COMPLETED
        assert list(orch.collection.memberships.values_list("film", flat=True)) == [
            feature.pk
        ]
        assert [f["title"] for f in orch.result["films"]] == ["Heat"]
        assert orch.result["shorts"] == [
            {"title": "Bolero", "year": 1960, "tmdb_id": short.tmdb_id, "runtime": 6}
        ]
        page = staff_client.get(
            reverse("siteadmin:collection_build", args=[orch.pk])
        ).content.decode()
        assert "Bolero" in page
        assert "feature films only" in page

    def test_an_older_build_with_no_shorts_entry_still_renders(self, staff_client):
        orch = _run_build([("Heat", FilmFactory(title="Heat", runtime=170))])
        orch.result.pop("shorts", None)
        orch.save(update_fields=["result"])
        r = staff_client.get(reverse("siteadmin:collection_build", args=[orch.pk]))
        assert r.status_code == 200
        assert "feature films only" not in r.content.decode()


class TestTheAdminMembershipEditor:
    def _add(self, client, film, collection):
        return client.post(
            reverse("siteadmin:film_collection_add", args=[film.pk]),
            {"collection": collection.pk},
        )

    def test_adding_a_short_is_refused_with_the_reason(self, staff_client):
        short, collection = FilmFactory(title="Bolero", runtime=6), CollectionFactory()
        r = self._add(staff_client, short, collection)
        assert r.status_code == 400
        assert r.json()["ok"] is False
        assert "feature films only" in r.json()["error"]
        assert not CollectionFilm.objects.filter(film=short).exists()

    def test_a_film_of_unknown_length_is_looked_up_first(self, staff_client):
        film, collection = FilmFactory(runtime=None), CollectionFactory()

        def sync(tmdb_id):
            Film.objects.filter(tmdb_id=tmdb_id).update(runtime=14)
            return Film.objects.get(tmdb_id=tmdb_id), False

        with patch("catalog.tmdb.sync_film", side_effect=sync) as m:
            r = self._add(staff_client, film, collection)
        m.assert_called_once_with(film.tmdb_id)
        assert r.status_code == 400
        assert not CollectionFilm.objects.filter(film=film).exists()

    def test_a_lookup_that_fails_does_not_block_the_film(self, staff_client):
        film, collection = FilmFactory(runtime=None), CollectionFactory()
        with patch("catalog.tmdb.sync_film", side_effect=tmdb.TMDBError("down")):
            r = self._add(staff_client, film, collection)
        assert r.json()["ok"] is True
        assert CollectionFilm.objects.filter(film=film).exists()

    def test_a_feature_goes_in_without_a_lookup(self, staff_client):
        film, collection = FilmFactory(runtime=120), CollectionFactory()
        with patch("catalog.tmdb.sync_film") as m:
            r = self._add(staff_client, film, collection)
        m.assert_not_called()
        assert r.json()["ok"] is True


class TestFillingInRunningTimes:
    def _sync(self, calls, runtime=100):
        def fake(tmdb_id):
            calls.append(tmdb_id)
            Film.objects.filter(tmdb_id=tmdb_id).update(runtime=runtime)
            return Film.objects.get(tmdb_id=tmdb_id), False

        return fake

    def _run(self, *args):
        out = StringIO()
        with patch("catalog.management.commands.refresh_tmdb._DELAY_SECONDS", 0):
            call_command("refresh_tmdb", *args, stdout=out, stderr=out)
        return out.getvalue()

    def test_it_takes_canon_films_never_asked_and_no_others(self):
        todo = FilmFactory()
        CollectionFilmFactory(film=todo)
        CollectionFilmFactory(film=todo)  # in two collections: still once
        known = FilmFactory(runtime=120)
        CollectionFilmFactory(film=known)
        FilmFactory()  # outside the canon

        calls = []
        with patch("catalog.tmdb.sync_film", side_effect=self._sync(calls)):
            self._run("--missing-runtime")
            first = list(calls)
            self._run("--missing-runtime")

        assert first == [todo.tmdb_id]
        assert calls == first  # a second run finds nothing left

    def test_a_film_tmdb_has_no_running_time_for_is_reported_not_counted(self):
        film = FilmFactory()
        CollectionFilmFactory(film=film)
        calls = []
        with patch(
            "catalog.tmdb.sync_film", side_effect=self._sync(calls, runtime=None)
        ):
            out = self._run("--missing-runtime")
        assert "Refreshed 0 film(s)" in out
        assert "1 answered without" in out

    def test_it_cannot_be_combined_with_another_mode(self):
        with pytest.raises(CommandError, match="separate modes"):
            self._run("--missing-runtime", "--missing-backdrops")
        with pytest.raises(CommandError, match="separate modes"):
            self._run("--missing-runtime", "--film", "1")


class TestTheCanonCheck:
    def _run(self, *args):
        out = StringIO()
        call_command("check_canon_films", *args, stdout=out, stderr=out)
        return out.getvalue()

    def test_a_canon_of_features_with_guides_is_clean(self):
        film = FilmFactory(runtime=120)
        CollectionFilmFactory(film=film)
        _guide(film)
        out = self._run("--check")
        assert "CANON_FILMS=1" in out
        assert "CANON_SHORTS=0" in out
        assert "CANON_NO_GUIDE=0" in out
        assert "CANON_RUNTIME_UNKNOWN=0" in out

    def test_it_names_a_short_that_is_in_the_canon(self):
        link = CollectionFilmFactory(film=FilmFactory(title="La Jetée", runtime=120))
        _guide(link.film)
        Film.objects.filter(pk=link.film_id).update(runtime=29)
        out = self._run()
        assert "CANON_SHORTS=1" in out
        assert "La Jetée" in out
        assert "29 min" in out

    def test_it_names_a_film_with_no_guide_and_says_if_it_was_declined(self):
        missing = FilmFactory(title="Unwritten", runtime=100)
        declined = FilmFactory(title="Unknown", runtime=100)
        for film in (missing, declined):
            CollectionFilmFactory(film=film)
        WatchGuideDecline.objects.create(film=declined, reason="Too obscure.")
        out = self._run()
        assert "CANON_NO_GUIDE=2" in out
        assert "Unwritten" in out
        assert "Unknown" in out
        assert "declined" in out

    def test_films_outside_the_canon_are_not_its_business(self):
        FilmFactory(runtime=5)  # a short a member logged; in no collection
        orphan = FilmFactory(runtime=120)
        CollectionFilmFactory(film=orphan)
        Film.objects.filter(pk=orphan.pk).update(orphaned_via_campaign=True, runtime=5)
        out = self._run("--check")
        assert "CANON_FILMS=0" in out
        assert "CANON_SHORTS=0" in out

    def test_an_unknown_running_time_is_reported_and_does_not_fail(self):
        film = FilmFactory(runtime=None)
        CollectionFilmFactory(film=film)
        _guide(film)
        out = self._run("--check")
        assert "CANON_RUNTIME_UNKNOWN=1" in out

    @pytest.mark.parametrize("problem", ["short", "no_guide"])
    def test_check_fails_on_a_short_or_a_missing_guide_after_printing(self, problem):
        film = FilmFactory(runtime=100)
        CollectionFilmFactory(film=film)
        if problem == "short":
            _guide(film)
            Film.objects.filter(pk=film.pk).update(runtime=10)
        out = StringIO()
        with pytest.raises(CommandError):
            call_command("check_canon_films", "--check", stdout=out, stderr=out)
        # The counts are printed BEFORE it fails: over `heroku run` the exit
        # code says nothing, so the lines are all a caller has.
        assert "CANON_SHORTS=" in out.getvalue()
        assert "CANON_NO_GUIDE=" in out.getvalue()

    def test_without_check_it_reports_and_does_not_fail(self):
        CollectionFilmFactory(film=FilmFactory(runtime=100))
        assert "CANON_NO_GUIDE=1" in self._run()
