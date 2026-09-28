"""Tests for the ``ai`` app: the deploy-gate command and the manual List flow."""

from datetime import timedelta
from io import StringIO
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from ai import pipeline
from ai.models import Orchestration
from ai.pipeline import _MAX_BUILD_IDLE, MANUAL_STEPS
from catalog.models import Collection, CollectionFilm
from tests.factories import FilmFactory, LensFactory

CLEAR = "No active collection builds"


def _lists_lens():
    return LensFactory(slug="lists", name="Lists")


def _synth(films):
    return {
        "short_description": "Short.",
        "description": "<p>Body</p>",
        "films": films,
        "sources": [{"name": "BFI", "url": "https://example.test/bfi"}],
    }


def _manual_orch(lens):
    return Orchestration.objects.create(
        kind=Orchestration.Kind.COLLECTION_BUILD,
        lens=lens,
        description="x",
        status=Orchestration.Status.PENDING,
        progress=[
            {"key": k, "label": lbl, "state": "pending", "detail": ""}
            for k, lbl in MANUAL_STEPS
        ],
    )


@pytest.mark.django_db
class TestManualListParsing:
    def test_parse_happy(self):
        raw = (
            '{"name":"Noir 101","short_description":"s","description":"<p>d</p>",'
            '"films":[{"title":"Double Indemnity","year":1944,"justification":"j"}],'
            '"sources":[{"name":"BFI","url":"https://x.test"}]}'
        )
        name, synth = pipeline.parse_manual_list_json(raw)
        assert name == "Noir 101"
        assert synth["films"][0]["title"] == "Double Indemnity"
        assert synth["films"][0]["year"] == 1944

    def test_parse_strips_code_fence(self):
        raw = '```json\n{"name":"N","short_description":"s","description":"d","films":[{"title":"T","year":1960}]}\n```'
        name, synth = pipeline.parse_manual_list_json(raw)
        assert name == "N" and len(synth["films"]) == 1

    def test_parse_rejects_missing_name(self):
        raw = '{"short_description":"s","description":"d","films":[{"title":"T"}]}'
        with pytest.raises(ValueError, match="name"):
            pipeline.parse_manual_list_json(raw)

    def test_parse_rejects_missing_films(self):
        raw = '{"name":"N","short_description":"s","description":"d","films":[]}'
        with pytest.raises(ValueError, match="films"):
            pipeline.parse_manual_list_json(raw)

    def test_parse_rejects_non_json(self):
        with pytest.raises(ValueError):
            pipeline.parse_manual_list_json("not json at all")


@pytest.mark.django_db
class TestManualPromptBuild:
    def test_fills_placeholders_and_keeps_attempt_markers(self):
        lens = _lists_lens()
        vals = {
            "name": "Great Noirs",
            "film_count": "12",
            "definition": "The essential noirs.",
            "sources": "- BFI: https://x.test",
        }
        cur, syn = pipeline.build_manual_prompts(lens, vals)
        assert "Great Noirs" in cur and "12" in cur
        assert "{{LIST_NAME}}" not in cur and "{{FILM_COUNT}}" not in cur
        # Synthesis keeps the paste markers for the human to fill by hand.
        assert "{{ATTEMPT_A}}" in syn and "{{ATTEMPT_B}}" in syn

    def test_missing_prompts_raise(self):
        lens = _lists_lens()
        pipeline.Prompt.objects.filter(name__startswith="lists_manual").delete()
        with pytest.raises(pipeline.Prompt.DoesNotExist):
            pipeline.build_manual_prompts(lens, {"name": "X"})


@pytest.mark.django_db
class TestResolveAndCreate:
    def test_builds_collection_from_resolved_films(self):
        lens = _lists_lens()
        film = FilmFactory()
        orch = _manual_orch(lens)
        synth = _synth(
            [{"title": "Double Indemnity", "year": 1944, "justification": "j"}]
        )
        with mock.patch("ai.pipeline._resolve_film", return_value=(film, True)):
            pipeline._resolve_and_create(orch, lens, "Noir 101", synth)
        orch.refresh_from_db()
        assert orch.status == Orchestration.Status.COMPLETED
        coll = Collection.objects.get(name="Noir 101")
        assert coll.lens == lens
        cf = CollectionFilm.objects.get(collection=coll, film=film)
        assert cf.justification == "j"
        assert orch.result["collection_id"] == coll.pk
        assert orch.result["unresolved"] == []

    def test_unresolved_film_is_recorded_not_fatal(self):
        lens = _lists_lens()
        orch = _manual_orch(lens)
        synth = _synth([{"title": "Ghost Film", "year": 1901, "justification": "j"}])
        with mock.patch("ai.pipeline._resolve_film", return_value=(None, False)):
            pipeline._resolve_and_create(orch, lens, "Empty List", synth)
        orch.refresh_from_db()
        assert orch.status == Orchestration.Status.COMPLETED
        coll = Collection.objects.get(name="Empty List")
        assert CollectionFilm.objects.filter(collection=coll).count() == 0
        assert orch.result["unresolved"] == [{"title": "Ghost Film", "year": 1901}]


@pytest.mark.django_db
class TestCancelBuild:
    def test_cancel_marks_running_build_failed(self):
        lens = _lists_lens()
        orch = _manual_orch(lens)  # PENDING (non-terminal)
        assert pipeline.cancel_build(orch.pk) is True
        orch.refresh_from_db()
        assert orch.status == Orchestration.Status.FAILED
        assert "cancelled" in orch.error.lower()

    def test_cancel_is_a_noop_on_a_terminal_build(self):
        lens = _lists_lens()
        orch = _manual_orch(lens)
        orch.status = Orchestration.Status.COMPLETED
        orch.save(update_fields=["status"])
        assert pipeline.cancel_build(orch.pk) is False
        orch.refresh_from_db()
        assert orch.status == Orchestration.Status.COMPLETED  # untouched

    def test_set_status_bails_when_editor_killed_the_build(self):
        lens = _lists_lens()
        orch = _manual_orch(lens)
        pipeline.cancel_build(orch.pk)  # editor kills it -> FAILED
        # the worker's next stage-boundary status write must abort, not advance
        with pytest.raises(pipeline.BuildCanceledError):
            pipeline._set_status(orch, Orchestration.Status.SYNTHESIZING)

    def test_killed_build_creates_no_collection(self):
        lens = _lists_lens()
        film = FilmFactory()
        orch = _manual_orch(lens)
        pipeline.cancel_build(orch.pk)  # killed before resolution runs
        synth = _synth([{"title": "T", "year": 1960, "justification": "j"}])
        with (
            mock.patch("ai.pipeline._resolve_film", return_value=(film, True)),
            pytest.raises(pipeline.BuildCanceledError),
        ):
            pipeline._resolve_and_create(orch, lens, "Killed List", synth)
        # the abort happens before any collection is written
        assert not Collection.objects.filter(name="Killed List").exists()


@pytest.mark.django_db
class TestStartManualIngest:
    def test_creates_orch_with_manual_steps(self):
        lens = _lists_lens()
        synth = _synth([{"title": "T", "year": 1960, "justification": None}])
        orch = pipeline.start_manual_ingest_async(lens, "My List", synth)
        assert orch.kind == Orchestration.Kind.COLLECTION_BUILD
        assert [s["key"] for s in orch.progress] == [k for k, _ in MANUAL_STEPS]
        assert "curate_a" not in {s["key"] for s in orch.progress}
        assert orch.lens == lens


def _make(status, *, updated=None, kind=Orchestration.Kind.COLLECTION_BUILD):
    o = Orchestration.objects.create(kind=kind, status=status, description="x")
    if updated is not None:
        # updated_at is auto_now, so bypass save() with an UPDATE to backdate it.
        Orchestration.objects.filter(pk=o.pk).update(updated_at=updated)
    return o


def _run():
    """Run the gate, returning its stdout. Raises CommandError if it blocks."""
    out = StringIO()
    call_command("active_builds", stdout=out)
    return out.getvalue()


@pytest.mark.django_db
class TestActiveBuildsGate:
    def test_no_builds_is_clear(self):
        assert CLEAR in _run()

    def test_only_terminal_builds_is_clear(self):
        _make(Orchestration.Status.COMPLETED)
        _make(Orchestration.Status.FAILED)
        _make(Orchestration.Status.REJECTED)
        assert CLEAR in _run()  # terminal states never block

    def test_active_build_blocks(self):
        o = _make(Orchestration.Status.CURATING)  # fresh → worker thread alive
        with pytest.raises(CommandError) as exc:
            call_command("active_builds")
        assert f"#{o.pk}" in str(exc.value)
        assert "in flight" in str(exc.value)

    def test_stale_build_is_reaped_not_blocking(self):
        # A non-terminal build whose worker thread is gone (updated_at well past
        # the idle ceiling) must be reaped and NOT block the deploy.
        stale = timezone.now() - timedelta(seconds=_MAX_BUILD_IDLE + 60)
        o = _make(Orchestration.Status.CURATING, updated=stale)
        assert CLEAR in _run()  # reaps the zombie, then clear — no CommandError
        o.refresh_from_db()
        assert o.status == Orchestration.Status.FAILED

    def test_active_build_of_other_kind_does_not_block(self):
        # Only collection builds run on the web-dyno thread the deploy restarts.
        _make(
            Orchestration.Status.CURATING,
            kind=Orchestration.Kind.CONNECTIVITY_TEST,
        )
        assert CLEAR in _run()  # non-build kinds are irrelevant to the gate

    def test_it_prints_a_machine_readable_count_when_clear(self):
        """`heroku run --no-tty` exits 0 even when the remote command raises, so
        a caller over it cannot see the exit code. This line is the only thing
        the pre-push hook and /deploy can act on — see scripts/
        pre_push_active_builds.sh, which fails CLOSED when it is absent."""
        assert "ACTIVE_BUILDS=0" in _run()

    def test_it_prints_the_count_even_while_blocking(self):
        """The sentinel has to come BEFORE the raise, or the one caller that
        needs it most — the remote one, mid-block — never sees it."""
        _make(Orchestration.Status.CURATING)
        _make(Orchestration.Status.CURATING)
        out = StringIO()
        with pytest.raises(CommandError):
            call_command("active_builds", stdout=out)
        assert "ACTIVE_BUILDS=2" in out.getvalue()
        assert "ACTIVE_BUILDS=0" not in out.getvalue()


@pytest.mark.django_db
class TestFilmResolution:
    """Regression cover for the mis-resolution class of bug: TMDB's first search
    hit is not a reliable match for short/generic titles. Real cases that shipped
    the wrong film into the canon: "Salesman" → "Star Spangled Salesman",
    "The Class" → "Front of the Class", "Dreams" → "Field of Dreams"."""

    def _hit(self, tmdb_id, title, date, popularity=10.0, original=None):
        return {
            "id": tmdb_id,
            "title": title,
            "original_title": original or title,
            "release_date": date,
            "popularity": popularity,
        }

    def test_exact_title_beats_a_more_popular_superstring(self):
        # The bug: the wrong film outranked the right one on TMDB relevance.
        wrong = self._hit(847603, "Star Spangled Salesman", "1968-02-09", 40.0)
        right = self._hit(27375, "Salesman", "1969-04-17", 5.0)
        assert pipeline._score_hit(right, "Salesman", 1969) > pipeline._score_hit(
            wrong, "Salesman", 1969
        )

    def test_exact_title_beats_a_leading_word_variant(self):
        wrong = self._hit(63193, "Front of the Class", "2008-12-07", 30.0)
        right = self._hit(24188, "The Class", "2008-09-24", 12.0)
        assert pipeline._score_hit(right, "The Class", 2008) > pipeline._score_hit(
            wrong, "The Class", 2008
        )

    def test_far_off_year_loses_to_the_asked_for_year(self):
        # "The Sorrow and the Pity" (1969) vs a 2024 documentary about it.
        wrong = self._hit(
            1262519,
            "The Sorrow and the Pity: The Film That Shocked France",
            "2024-03-20",
            20.0,
        )
        right = self._hit(9999, "The Sorrow and the Pity", "1971-03-16", 3.0)
        score_args = ("The Sorrow and the Pity", 1971)
        assert pipeline._score_hit(right, *score_args) > pipeline._score_hit(
            wrong, *score_args
        )

    def test_accents_and_articles_do_not_break_the_match(self):
        hit = self._hit(1, "Amelie", "2001-04-25")
        assert pipeline._norm_title("Amélie") == pipeline._norm_title("Amelie")
        assert pipeline._score_hit(hit, "Amélie", 2001) > 0

    def test_pinned_tmdb_id_bypasses_search_entirely(self):
        film = FilmFactory()
        with (
            mock.patch("catalog.tmdb.search_movie") as search,
            mock.patch("catalog.tmdb.sync_film", return_value=(film, True)) as sync,
        ):
            got, created = pipeline._resolve_film(
                {"title": "Salesman", "year": 1969, "tmdb_id": 27375}
            )
        assert (got, created) == (film, True)
        sync.assert_called_once_with(27375)
        search.assert_not_called()  # the whole point of a pin

    def test_resolution_picks_the_best_hit_not_the_first(self):
        wrong = self._hit(847603, "Star Spangled Salesman", "1968-02-09", 40.0)
        right = self._hit(27375, "Salesman", "1969-04-17", 5.0)
        film = FilmFactory()
        with (
            mock.patch("catalog.tmdb.search_movie", return_value=[wrong, right]),
            mock.patch("catalog.tmdb.sync_film", return_value=(film, True)) as sync,
        ):
            pipeline._resolve_film({"title": "Salesman", "year": 1969})
        sync.assert_called_once_with(27375)

    def test_parse_keeps_an_optional_tmdb_id(self):
        raw = (
            '{"name":"L","short_description":"s","description":"<p>d</p>",'
            '"films":[{"title":"Salesman","year":1969,"tmdb_id":27375,'
            '"justification":"j"},{"title":"Other","year":1970,"justification":"j"}]}'
        )
        _name, parsed = pipeline.parse_manual_list_json(raw)
        assert parsed["films"][0]["tmdb_id"] == 27375
        assert parsed["films"][1]["tmdb_id"] is None  # absent is fine

    def test_mismatched_match_is_flagged_suspect(self):
        film = FilmFactory(title="Star Spangled Salesman")
        assert pipeline._is_suspect_match({"title": "Salesman"}, film) is True

    def test_good_match_and_pinned_match_are_not_suspect(self):
        film = FilmFactory(title="Salesman")
        assert pipeline._is_suspect_match({"title": "Salesman"}, film) is False
        # A pin is exact by definition, so it is never flagged.
        odd = FilmFactory(title="Something Else")
        assert (
            pipeline._is_suspect_match({"title": "Salesman", "tmdb_id": 27375}, odd)
            is False
        )
