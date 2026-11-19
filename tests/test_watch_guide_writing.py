"""Writing Watch Guides: the per-film model call, the build stage that makes it
for a new collection's films, and the command that backfills the canon."""

import datetime
import json
from unittest import mock

import pytest
from cryptography.fernet import Fernet
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from ai import pipeline, watch_guide
from ai.models import LLM, LLMLog, Orchestration, Prompt
from catalog.models import WatchGuide, WatchGuideDecline
from ops.models import InfraNotification, Log
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
)

pytestmark = pytest.mark.django_db


def _points(tag, n=watch_guide.POINTS):
    return [
        {"lead": f"{tag} claim {i}.", "text": f"{tag} support {i}."} for i in range(n)
    ]


def _reply(**over):
    body = {"case": _points("Case"), "briefing": _points("Briefing")}
    body.update(over)
    return (json.dumps(body), {})


@pytest.fixture
def wired(settings, monkeypatch):
    """The seeded prompt with a key on its model, and films written one at a
    time on the test's own thread (pool threads cannot see a test's
    uncommitted rows)."""
    settings.FIELD_ENCRYPTION_KEY = Fernet.generate_key().decode()
    llm = Prompt.objects.get(name="watch_guide").primary_llm
    llm.api_key = "k-test"
    llm.save()
    monkeypatch.setattr(watch_guide, "DEFAULT_WORKERS", 1)
    return llm


def _orch():
    return Orchestration.objects.create(
        kind=Orchestration.Kind.WATCH_GUIDE, description="t", status="curating"
    )


def _canon_film(**kw):
    film = FilmFactory(**kw)
    CollectionFilmFactory(film=film)
    return film


class TestTheSeededPrompt:
    def test_it_is_seeded_and_wired_to_the_model_that_closes_the_build(self):
        prompt = Prompt.objects.get(name="watch_guide")
        assert prompt.primary_llm.platform == LLM.Platform.GOOGLE
        assert "NO SPOILERS" in prompt.body

    def test_the_briefing_starts_from_what_will_confuse_a_viewer_today(self):
        body = Prompt.objects.get(name="watch_guide").body
        assert "five things most likely to confuse a modern-day viewer" in body
        # Both worlds: the one on screen and the one it was made in.
        assert "the one the story is set in and the one the film was made" in body
        assert "do not explain story events" in body
        # The wording it replaced is gone, and the rest of the prompt is intact.
        assert "first audience walked in knowing" not in body
        assert "NO SPOILERS" in body
        assert "THE CASE" in body

    def test_a_reworded_prompt_is_left_alone_by_the_briefing_update(self):
        import importlib

        from django.apps import apps

        mig = importlib.import_module("ai.migrations.0025_watch_guide_briefing_brief")
        Prompt.objects.filter(name="watch_guide").update(body="An editor's own text.")
        mig.forwards(apps, None)
        assert Prompt.objects.get(name="watch_guide").body == "An editor's own text."

    def test_it_is_a_registered_requirement(self):
        from ops.config_manifest import REQUIRED_PROMPTS

        assert "watch_guide" in REQUIRED_PROMPTS


class TestThePromptSent:
    def test_it_names_the_film_its_year_and_its_collections(self):
        film = FilmFactory(title="Stalker", release_date=datetime.date(1979, 5, 25))
        CollectionFilmFactory(
            film=film, collection=CollectionFactory(name="Slow Cinema")
        )
        text = watch_guide.build_prompt("RULES", film)

        assert text.startswith("RULES")
        assert "Title: Stalker" in text
        assert "Year: 1979" in text
        assert "Slow Cinema" in text
        assert f"Exactly {watch_guide.POINTS} points" in text

    def test_nothing_from_tmdbs_descriptive_data_goes_out(self):
        film = FilmFactory(
            title="Stalker",
            overview="A guide leads two men into the Zone.",
            director="Andrei Tarkovsky",
            country="SU",
        )
        text = watch_guide.build_prompt("RULES", film)
        assert "the Zone" not in text
        assert "Tarkovsky" not in text


class TestParsingTheReply:
    def test_a_good_reply_becomes_two_lists_of_five(self):
        out = watch_guide.parse_reply(_reply()[0])
        assert [len(out[s]) for s in watch_guide.SECTIONS] == [5, 5]
        assert out["case"][0] == {"lead": "Case claim 0.", "text": "Case support 0."}

    def test_a_fenced_reply_with_chatter_still_parses(self):
        raw = "Here you go:\n```json\n" + _reply()[0] + "\n```"
        assert len(watch_guide.parse_reply(raw)["briefing"]) == 5

    @pytest.mark.parametrize(
        ("raw", "clean"),
        [
            ("It is *really* good.", "It is really good."),
            ("An _odd_ one.", "An odd one."),
            ("It is <b>bold</b> and <i>slanted</i>.", "It is bold and slanted."),
            ("M*A*S*H ran for years.", "M*A*S*H ran for years."),
            ("It runs < 90 minutes.", "It runs < 90 minutes."),
            ("snake_case stays.", "snake_case stays."),
        ],
    )
    def test_markup_goes_and_real_punctuation_stays(self, raw, clean):
        pts = _points("Case")
        pts[0] = {"lead": raw, "text": "Fine."}
        assert watch_guide.parse_reply(_reply(case=pts)[0])["case"][0]["lead"] == clean

    @pytest.mark.parametrize("bad", [7, True, None, ["a"], {"x": 1}])
    def test_a_point_that_is_not_text_is_refused(self, bad):
        pts = _points("Case")
        pts[2] = {"lead": bad, "text": "Fine."}
        with pytest.raises(watch_guide.GuideError, match=r"not plain text|missing"):
            watch_guide.parse_reply(_reply(case=pts)[0])

    def test_look_ups_are_kept_in_the_text_and_taken_out_of_the_claim(self):
        pts = _points("Briefing")
        pts[0] = {
            "lead": "It is set during [[Italian unification]].",
            "text": "[[Giuseppe Garibaldi]] led the Redshirts into [[Sicily]].",
        }
        out = watch_guide.parse_reply(_reply(briefing=pts)[0])
        assert out["briefing"][0] == {
            "lead": "It is set during Italian unification.",
            "text": "[[Giuseppe Garibaldi]] led the Redshirts into [[Sicily]].",
        }

    def test_the_model_is_told_how_to_mark_them(self):
        text = watch_guide.build_prompt("RULES", FilmFactory())
        assert "[[Giuseppe Garibaldi]]" in text
        assert "Wikipedia" in text
        assert 'Do not put brackets in a "lead"' in text

    def test_brackets_do_not_count_against_a_points_length(self):
        pts = _points("Case")
        words = "word " * 120  # 600 characters of prose
        pts[0] = {"lead": "Fine.", "text": words + " ".join(["[[Name]]"] * 12)}
        assert len(pts[0]["text"]) > watch_guide._TEXT_MAX
        assert watch_guide.parse_reply(_reply(case=pts)[0])["case"][0]["text"]

    def test_markdown_and_stray_whitespace_are_cleaned_out(self):
        pts = _points("Case")
        pts[0] = {"lead": "  **It changed\n action.** ", "text": "It  did."}
        out = watch_guide.parse_reply(_reply(case=pts)[0])
        assert out["case"][0] == {"lead": "It changed action.", "text": "It did."}

    @pytest.mark.parametrize(
        ("reply", "says"),
        [
            ('{"error": "I do not know this film."}', "declined"),
            (_reply(case=_points("Case", 4))[0], "Expected 5 points in 'case'"),
            (_reply(briefing="none")[0], "Expected 5 points in 'briefing'"),
            (
                _reply(case=[*_points("Case", 4), {"lead": "", "text": "x"}])[0],
                "missing",
            ),
            (
                _reply(case=[*_points("Case", 4), {"lead": "x" * 400, "text": "x"}])[0],
                "too long",
            ),
            ("no json here", "no JSON object"),
            ("{not json}", "not valid JSON"),
        ],
    )
    def test_anything_else_is_refused_whole(self, reply, says):
        with pytest.raises(watch_guide.GuideError, match=says):
            watch_guide.parse_reply(reply)


class TestWritingOneGuide:
    def test_it_stores_the_guide_and_logs_the_call(self, wired):
        film, orch = _canon_film(title="Heat"), _orch()
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            guide, written = watch_guide.write_guide(
                film, orch, prompt=Prompt.objects.get(name="watch_guide"), llm=wired
            )
        assert written is True
        assert guide.film == film
        assert guide.points("case")[0] == ("Case claim 0.", "Case support 0.")
        assert guide.written_by == watch_guide.llm_label(wired)
        assert m.call_args[0][0] == orch
        assert "Title: Heat" in m.call_args[0][2]
        # Real limits, not the connectivity test's tiny defaults.
        assert m.call_args[1]["max_tokens"] >= 4000
        assert m.call_args[1]["timeout"] >= 60

    def test_a_slow_model_is_given_time_to_finish(self, wired):
        # A model that reasons at length took more than three minutes on about
        # one film in six, and every one of those was cut off and paid for
        # twice. The limit is there to catch a stalled call, not a slow one.
        film, orch = _canon_film(title="Dunkirk"), _orch()
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            watch_guide.write_guide(
                film, orch, prompt=Prompt.objects.get(name="watch_guide"), llm=wired
            )
        assert m.call_args[1]["timeout"] >= 600

    def test_a_film_that_has_one_is_not_written_again(self, wired):
        film = _canon_film()
        WatchGuide.objects.create(
            film=film, case=_points("Old"), briefing=_points("Old")
        )
        with mock.patch("ai.watch_guide.call_and_log") as m:
            guide, written = watch_guide.write_guide(
                film, _orch(), prompt=Prompt.objects.get(name="watch_guide"), llm=wired
            )
        assert written is False
        assert guide.case[0]["lead"] == "Old claim 0."
        m.assert_not_called()

    def test_force_rewrites_it(self, wired):
        film = _canon_film()
        WatchGuide.objects.create(
            film=film, case=_points("Old"), briefing=_points("Old")
        )
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()):
            guide, written = watch_guide.write_guide(
                film,
                _orch(),
                prompt=Prompt.objects.get(name="watch_guide"),
                llm=wired,
                force=True,
            )
        assert written is True
        assert WatchGuide.objects.filter(film=film).count() == 1
        assert guide.case[0]["lead"] == "Case claim 0."

    def test_a_guide_that_appeared_during_the_call_is_left_standing(self, wired):
        """The call can take minutes. If another run, or an editor, gave the
        film a guide meanwhile, theirs stays."""
        film = _canon_film()

        def fake(*a, **k):
            WatchGuide.objects.create(
                film=film, case=_points("Theirs"), briefing=_points("Theirs")
            )
            return _reply()

        with mock.patch("ai.watch_guide.call_and_log", side_effect=fake):
            guide, written = watch_guide.write_guide(
                film, _orch(), prompt=Prompt.objects.get(name="watch_guide"), llm=wired
            )
        assert written is False
        assert guide.case[0]["lead"] == "Theirs claim 0."
        assert WatchGuide.objects.filter(film=film).count() == 1

    @pytest.mark.parametrize(
        "fake",
        [
            {"side_effect": RuntimeError("api down")},
            {"return_value": ('{"error": "unknown film"}', {})},
            {"return_value": ("garbage", {})},
        ],
    )
    def test_a_failed_call_or_bad_reply_stores_nothing(self, wired, fake):
        film = _canon_film()
        with (
            mock.patch("ai.watch_guide.call_and_log", **fake),
            pytest.raises(watch_guide.GuideError),
        ):
            watch_guide.write_guide(
                film, _orch(), prompt=Prompt.objects.get(name="watch_guide"), llm=wired
            )
        assert not WatchGuide.objects.filter(film=film).exists()


class TestConfiguration:
    def test_a_missing_key_is_one_clear_message(self):
        with pytest.raises(watch_guide.GuideError, match="No API key"):
            watch_guide.configuration()

    def test_a_missing_prompt_says_so(self):
        Prompt.objects.filter(name="watch_guide").delete()
        with pytest.raises(watch_guide.GuideError, match="prompt is missing"):
            watch_guide.configuration()

    def test_an_unconfigured_batch_attempts_nothing(self):
        film = _canon_film()
        with (
            mock.patch("ai.watch_guide.call_and_log") as m,
            pytest.raises(watch_guide.GuideError),
        ):
            watch_guide.write_many([film.pk], _orch())
        m.assert_not_called()


class TestWritingMany:
    def test_one_bad_film_does_not_stop_the_rest(self, wired):
        good, bad, also = (
            _canon_film(title="Good"),
            _canon_film(title="Bad"),
            _canon_film(title="Also"),
        )

        def fake(orch, llm, prompt_text, **kw):
            if "Title: Bad" in prompt_text:
                raise RuntimeError("timeout")
            return _reply()

        seen = []
        with mock.patch("ai.watch_guide.call_and_log", side_effect=fake):
            out = watch_guide.write_many(
                [good.pk, bad.pk, also.pk],
                _orch(),
                on_done=lambda done, total, r: seen.append((done, total, r["outcome"])),
            )

        assert {r["title"] for r in out["written"]} == {"Good", "Also"}
        assert [r["title"] for r in out["failed"]] == ["Bad"]
        assert "timeout" in out["failed"][0]["error"]
        assert seen == [(1, 3, "written"), (2, 3, "failed"), (3, 3, "written")]
        assert WatchGuide.objects.count() == 2

    def test_a_stop_leaves_the_unstarted_films_alone(self, wired):
        films = [_canon_film() for _ in range(3)]
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            out = watch_guide.write_many(
                [f.pk for f in films], _orch(), should_stop=lambda: True
            )
        assert len(out["written"]) == 1
        assert len(out["stopped"]) == 2
        assert m.call_count == 1

    def test_an_unreachable_model_stops_the_batch_instead_of_timing_out_all_night(
        self, wired
    ):
        films = [_canon_film() for _ in range(10)]
        with mock.patch(
            "ai.watch_guide.call_and_log", side_effect=RuntimeError("down")
        ) as m:
            out = watch_guide.write_many([f.pk for f in films], _orch())

        limit = watch_guide._MAX_CALL_FAILURES_IN_A_ROW
        assert m.call_count == limit
        assert out["gave_up"] is True
        assert len(out["failed"]) == limit
        assert len(out["stopped"]) == 10 - limit

    def test_films_the_model_declines_do_not_count_as_an_outage(self, wired):
        films = [_canon_film() for _ in range(10)]
        declined = ('{"error": "unknown film"}', {})
        with mock.patch("ai.watch_guide.call_and_log", return_value=declined) as m:
            out = watch_guide.write_many([f.pk for f in films], _orch())
        # Two calls a film: the plain one, then the one with web search.
        assert m.call_count == 20
        assert out["gave_up"] is False
        assert len(out["failed"]) == 10
        assert all(r["declined"] for r in out["failed"])

    def test_a_broken_progress_callback_loses_nothing(self, wired):
        films = [_canon_film() for _ in range(2)]

        def boom(*a):
            raise OSError("pipe closed")

        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()):
            out = watch_guide.write_many([f.pk for f in films], _orch(), on_done=boom)
        assert len(out["written"]) == 2

    def test_a_broken_stop_check_stops_the_batch(self, wired):
        films = [_canon_film() for _ in range(3)]

        def boom():
            raise RuntimeError("database gone")

        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            out = watch_guide.write_many(
                [f.pk for f in films], _orch(), should_stop=boom
            )
        assert m.call_count == 1
        assert len(out["stopped"]) == 2

    def test_canon_films_are_the_ones_in_a_collection_and_not_orphaned(self):
        inside = _canon_film()
        FilmFactory()  # logged by someone, never in a collection
        orphan = _canon_film(orphaned_via_campaign=True)
        twice = _canon_film()
        CollectionFilmFactory(film=twice)

        ids = list(watch_guide.canon_films().values_list("pk", flat=True))
        assert sorted(ids) == sorted([inside.pk, twice.pk])
        assert orphan.pk not in ids


# ------------------------------------------------------------ the build stage


def _build_orch(lens):
    return Orchestration.objects.create(
        kind=Orchestration.Kind.COLLECTION_BUILD,
        lens=lens,
        description="x",
        status=Orchestration.Status.PENDING,
        progress=[
            {"key": k, "label": lbl, "state": "pending", "detail": ""}
            for k, lbl in pipeline.MANUAL_STEPS
        ],
    )


def _synth(titles):
    return {
        "short_description": "Short.",
        "description": "<p>Body</p>",
        "films": [{"title": t, "year": 1960} for t in titles],
        "sources": [],
    }


def _run_build(titles, films):
    lens = LensFactory(slug="lists", name="Lists")
    orch = _build_orch(lens)
    by_title = dict(zip(titles, films, strict=True))
    with mock.patch(
        "ai.pipeline._resolve_film",
        side_effect=lambda fw: (by_title[fw["title"]], True),
    ):
        pipeline._resolve_and_create(orch, lens, "A New List", _synth(titles))
    orch.refresh_from_db()
    return orch


def _step(orch, key):
    return next(s for s in orch.progress if s["key"] == key)


class TestTheBuildWritesGuides:
    def test_both_step_lists_carry_the_stage_last(self):
        assert pipeline.STEPS[-1][0] == "guides"
        assert pipeline.MANUAL_STEPS[-1][0] == "guides"

    def test_a_new_collections_films_get_guides(self, wired):
        films = [FilmFactory(title="One"), FilmFactory(title="Two")]
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            orch = _run_build(["One", "Two"], films)

        assert orch.status == Orchestration.Status.COMPLETED
        assert orch.collection is not None
        assert WatchGuide.objects.filter(film__in=films).count() == 2
        assert orch.result["guides"]["written"] == 2
        assert _step(orch, "guides")["state"] == "done"
        # Logged on the build's own run.
        assert m.call_args[0][0].pk == orch.pk

    def test_a_film_that_already_has_one_costs_nothing(self, wired):
        old, new = FilmFactory(title="Old"), FilmFactory(title="New")
        WatchGuide.objects.create(
            film=old, case=_points("Kept"), briefing=_points("Kept")
        )
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            orch = _run_build(["Old", "New"], [old, new])

        assert m.call_count == 1
        assert orch.result["guides"] == {
            "written": 1,
            "skipped": 1,
            "failed": 0,
            "stopped": 0,
            "note": "",
        }
        assert old.watch_guide.case[0]["lead"] == "Kept claim 0."

    def test_a_failed_guide_never_fails_the_build(self, wired):
        film = FilmFactory(title="One")
        with mock.patch(
            "ai.watch_guide.call_and_log", side_effect=RuntimeError("down")
        ):
            orch = _run_build(["One"], [film])

        assert orch.status == Orchestration.Status.COMPLETED
        assert orch.collection.memberships.count() == 1
        assert orch.result["guides"]["failed"] == 1
        assert _step(orch, "guides")["state"] == "error"
        note = InfraNotification.objects.get(source="watch_guide")
        assert note.related_pk == orch.pk
        assert "write_watch_guides" in note.message

    def test_with_no_key_the_build_completes_and_says_why_it_skipped(self):
        film = FilmFactory(title="One")
        with mock.patch("ai.watch_guide.call_and_log") as m:
            orch = _run_build(["One"], [film])

        m.assert_not_called()
        assert orch.status == Orchestration.Status.COMPLETED
        assert "No API key" in orch.result["guides"]["note"]
        assert "Skipped" in _step(orch, "guides")["detail"]
        assert not InfraNotification.objects.filter(source="watch_guide").exists()

    def test_an_exploding_stage_still_completes_the_build(self, wired):
        film = FilmFactory(title="One")
        with mock.patch("ai.watch_guide.write_many", side_effect=ValueError("boom")):
            orch = _run_build(["One"], [film])
        assert orch.status == Orchestration.Status.COMPLETED
        assert "boom" in orch.result["guides"]["note"]
        assert _step(orch, "guides")["state"] == "error"
        assert "boom" in _step(orch, "guides")["detail"]
        assert InfraNotification.objects.get(source="watch_guide").related_pk == orch.pk

    def test_a_kill_during_the_stage_stops_writing_but_keeps_the_collection(
        self, wired
    ):
        films = [FilmFactory(title=t) for t in ("One", "Two", "Three")]

        def fake(orch, llm, prompt_text, **kw):
            Orchestration.objects.filter(pk=orch.pk).update(
                status=Orchestration.Status.FAILED
            )
            return _reply()

        with mock.patch("ai.watch_guide.call_and_log", side_effect=fake) as m:
            orch = _run_build(["One", "Two", "Three"], films)

        assert m.call_count == 1
        assert orch.result["guides"]["stopped"] == 2
        # The collection was made, so the run says so and points at it.
        assert orch.status == Orchestration.Status.COMPLETED
        assert orch.collection.memberships.count() == 3
        assert orch.error == ""


class TestAnInterruptedGuidesStage:
    """Once the collection exists, nothing may tell an editor it does not —
    they would build it a second time."""

    def _mid_guides(self):
        from django.utils import timezone

        lens = LensFactory(slug="lists", name="Lists")
        orch = _build_orch(lens)
        col = CollectionFactory(lens=lens, name="Made Already")
        steps = orch.progress
        steps[-1]["state"] = "running"
        Orchestration.objects.filter(pk=orch.pk).update(
            status=Orchestration.Status.RESOLVING_FILMS,
            collection=col,
            progress=steps,
            result={"collection_id": col.pk, "collection_name": col.name},
            updated_at=timezone.now() - timezone.timedelta(hours=2),
        )
        orch.refresh_from_db()
        return orch, col

    def test_a_kill_says_the_collection_was_kept(self):
        orch, _col = self._mid_guides()
        assert pipeline.cancel_build(orch.pk) is True
        orch.refresh_from_db()
        assert "already created" in orch.error
        assert "no collection is created" not in orch.error
        assert _step(orch, "guides")["detail"] == "Stopped by an editor."

    def test_a_kill_before_the_collection_exists_still_says_none_was_made(self):
        lens = LensFactory(slug="lists", name="Lists")
        orch = _build_orch(lens)
        assert pipeline.cancel_build(orch.pk) is True
        orch.refresh_from_db()
        assert orch.error == pipeline._CANCELED_MESSAGE

    def test_a_stalled_run_with_a_collection_is_finished_not_failed(self):
        orch, col = self._mid_guides()
        assert pipeline.reap_stalled_builds(orch.pk) == 1
        orch.refresh_from_db()
        assert orch.status == Orchestration.Status.COMPLETED
        assert orch.error == ""
        assert orch.collection == col
        assert "Interrupted" in orch.result["guides"]["note"]
        assert _step(orch, "guides")["state"] == "error"
        note = InfraNotification.objects.get(source="watch_guide")
        assert "write_watch_guides" in note.message
        assert not InfraNotification.objects.filter(source="collection_build").exists()

    def test_a_stalled_run_with_no_collection_is_still_failed(self):
        orch, _col = self._mid_guides()
        Orchestration.objects.filter(pk=orch.pk).update(collection=None)
        assert pipeline.reap_stalled_builds(orch.pk) == 1
        orch.refresh_from_db()
        assert orch.status == Orchestration.Status.FAILED
        assert orch.error == pipeline._STALLED_MESSAGE

    def test_the_failed_page_points_at_the_collection_it_made(self, staff_client):
        from django.urls import reverse

        orch, col = self._mid_guides()
        pipeline.cancel_build(orch.pk)
        body = staff_client.get(
            reverse("siteadmin:collection_build", args=[orch.pk])
        ).content.decode()
        assert "Nothing was saved" not in body
        assert "do not build it again" in body
        assert reverse("siteadmin:collection_edit", args=[col.pk]) in body


class TestTheBuildSummary:
    def test_it_reports_the_guides(self, staff_client):
        from django.urls import reverse

        lens = LensFactory(slug="lists", name="Lists")
        col = CollectionFactory(lens=lens)
        orch = _build_orch(lens)
        Orchestration.objects.filter(pk=orch.pk).update(
            status=Orchestration.Status.COMPLETED,
            collection=col,
            result={
                "collection_id": col.pk,
                "collection_name": col.name,
                "films": [],
                "unresolved": [],
                "guides": {
                    "written": 2,
                    "skipped": 1,
                    "failed": 1,
                    "stopped": 0,
                    "note": "",
                },
            },
        )
        body = staff_client.get(
            reverse("siteadmin:collection_build", args=[orch.pk])
        ).content.decode()
        assert "2 written" in body
        assert "1 already had one" in body
        assert "1 could not be written" in body
        assert "write_watch_guides --write" in body

    def test_an_older_build_with_no_guides_entry_still_renders(self, staff_client):
        from django.urls import reverse

        lens = LensFactory(slug="lists", name="Lists")
        col = CollectionFactory(lens=lens)
        orch = _build_orch(lens)
        Orchestration.objects.filter(pk=orch.pk).update(
            status=Orchestration.Status.COMPLETED,
            collection=col,
            result={
                "collection_id": col.pk,
                "collection_name": col.name,
                "films": [],
                "unresolved": [],
            },
        )
        resp = staff_client.get(reverse("siteadmin:collection_build", args=[orch.pk]))
        assert resp.status_code == 200
        assert "Watch Guides" not in resp.content.decode()


# ------------------------------------------------------------- the backfill


class TestTheBackfillCommand:
    def test_with_no_flags_it_only_counts(self, wired, capsys):
        _canon_film()
        _canon_film()
        with mock.patch("ai.watch_guide.call_and_log") as m:
            call_command("write_watch_guides")
        m.assert_not_called()
        assert "GUIDES_MISSING=2" in capsys.readouterr().out
        assert not WatchGuide.objects.exists()
        assert not Orchestration.objects.filter(kind="watch_guide").exists()

    def test_write_fills_every_canon_film_and_only_those(self, wired, capsys):
        a, b = _canon_film(title="A"), _canon_film(title="B")
        outside = FilmFactory(title="Outside")
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()):
            call_command("write_watch_guides", "--write")

        out = capsys.readouterr().out
        assert "GUIDES_WRITTEN=2" in out
        assert "GUIDES_FAILED=0" in out
        assert "GUIDES_MISSING=0" in out
        assert WatchGuide.objects.filter(film__in=[a, b]).count() == 2
        assert not WatchGuide.objects.filter(film=outside).exists()
        run = Orchestration.objects.get(kind="watch_guide")
        assert run.status == Orchestration.Status.COMPLETED
        assert Log.objects.get(source="write_watch_guides").result == Log.Result.SUCCESS

    def test_a_second_run_writes_nothing(self, wired, capsys):
        _canon_film()
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            call_command("write_watch_guides", "--write")
            call_command("write_watch_guides", "--write")
        assert m.call_count == 1
        assert "GUIDES_WRITTEN=0" in capsys.readouterr().out

    def test_limit_caps_one_run(self, wired, capsys):
        for _ in range(3):
            _canon_film()
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            call_command("write_watch_guides", "--write", "--limit", "2")
        assert m.call_count == 2
        assert "GUIDES_MISSING=1" in capsys.readouterr().out

    def test_failures_are_reported_alerted_and_left_for_next_time(self, wired, capsys):
        _canon_film(title="Bad")
        with mock.patch(
            "ai.watch_guide.call_and_log", side_effect=RuntimeError("down")
        ):
            call_command("write_watch_guides", "--write")

        captured = capsys.readouterr()
        assert "GUIDES_FAILED=1" in captured.out
        assert "GUIDES_MISSING=1" in captured.out
        assert "Bad" in captured.err
        assert Log.objects.get(source="write_watch_guides").result == Log.Result.WARNING
        assert InfraNotification.objects.filter(source="watch_guide").count() == 1

    def test_without_a_key_it_refuses_before_starting_a_run(self):
        _canon_film()
        with pytest.raises(CommandError, match="No API key"):
            call_command("write_watch_guides", "--write")
        assert not Orchestration.objects.filter(kind="watch_guide").exists()

    def test_an_interrupted_run_is_closed_off_and_reported(self, wired, capsys):
        _canon_film()
        _canon_film()
        with (
            mock.patch("ai.watch_guide.call_and_log", side_effect=KeyboardInterrupt),
            pytest.raises(KeyboardInterrupt),
        ):
            call_command("write_watch_guides", "--write")

        run = Orchestration.objects.get(kind="watch_guide")
        assert run.status == Orchestration.Status.FAILED
        assert "interrupted" in run.error
        assert "GUIDES_MISSING=2" in capsys.readouterr().out
        assert Log.objects.get(source="write_watch_guides").result == Log.Result.ERROR
        assert InfraNotification.objects.filter(source="watch_guide").count() == 1

    def test_an_unreachable_model_ends_the_run_early_and_says_so(self, wired, capsys):
        for _ in range(9):
            _canon_film()
        with mock.patch(
            "ai.watch_guide.call_and_log", side_effect=RuntimeError("down")
        ) as m:
            call_command("write_watch_guides", "--write")
        assert m.call_count == watch_guide._MAX_CALL_FAILURES_IN_A_ROW
        log = Log.objects.get(source="write_watch_guides")
        assert "could not be reached" in log.message
        assert "GUIDES_MISSING=9" in capsys.readouterr().out

    def test_force_needs_named_films(self, wired):
        with pytest.raises(CommandError, match="--force needs --film"):
            call_command("write_watch_guides", "--write", "--force")

    def test_force_rewrites_only_the_named_film(self, wired):
        named, other = _canon_film(), _canon_film()
        for f in (named, other):
            WatchGuide.objects.create(
                film=f, case=_points("Old"), briefing=_points("Old")
            )
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            call_command(
                "write_watch_guides", "--write", "--force", "--film", str(named.tmdb_id)
            )
        assert m.call_count == 1
        named.watch_guide.refresh_from_db()
        other.watch_guide.refresh_from_db()
        assert named.watch_guide.case[0]["lead"] == "Case claim 0."
        assert other.watch_guide.case[0]["lead"] == "Old claim 0."

    def test_the_real_call_layer_logs_each_film(self, wired):
        _canon_film()
        with mock.patch("ai.integrations._dispatch", return_value=_reply()):
            call_command("write_watch_guides", "--write")
        run = Orchestration.objects.get(kind="watch_guide")
        assert LLMLog.objects.filter(orchestration=run).count() == 2


class TestTheExchangesPagesWithABigRun:
    def test_the_list_totals_tokens_without_loading_bodies(self, staff_client, wired):
        from django.urls import reverse

        _canon_film()
        meta = {"input_tokens": 100, "output_tokens": 40}
        with mock.patch("ai.integrations._dispatch", return_value=(_reply()[0], meta)):
            call_command("write_watch_guides", "--write")
        body = staff_client.get(reverse("siteadmin:exchanges_list")).content.decode()
        assert "140" in body

    def test_the_detail_page_shows_only_the_latest_legs_of_a_huge_run(
        self, staff_client, wired, monkeypatch
    ):
        from django.urls import reverse

        from siteadmin import views

        monkeypatch.setattr(views, "_EXCHANGE_LEGS_SHOWN", 2)
        orch = _orch()
        for i in range(5):
            LLMLog.objects.create(
                orchestration=orch, llm=wired, direction="to_llm", body=f"leg-{i}"
            )
        body = staff_client.get(
            reverse("siteadmin:exchange_detail", args=[orch.pk])
        ).content.decode()
        assert "showing the latest 2" in body
        assert "leg-4" in body
        assert "leg-0" not in body


class TestWritingOnSeveralThreads:
    """The pool path production uses. A pool thread has its own database
    connection and cannot see a test's uncommitted rows, so the per-film worker
    is stood in for here and what is tested is the pool itself: that every film
    is collected, that a stop reaches the films still queued, and that an
    interrupt does not drain the queue."""

    def _fake_worker(self, calls, delay=0.0):
        import time

        def worker(pk, orch_pk, prompt_pk, llm_pk, force, stop, own_connection):
            assert own_connection is True
            if stop.is_set():
                return {"pk": pk, "title": f"Film {pk}", "outcome": "stopped"}
            calls.append(pk)
            time.sleep(delay)
            return {"pk": pk, "title": f"Film {pk}", "outcome": "written"}

        return worker

    def test_every_film_is_collected_in_completion_order(self, wired):
        calls, seen = [], []
        with mock.patch("ai.watch_guide._write_one", self._fake_worker(calls)):
            out = watch_guide.write_many(
                list(range(1, 7)),
                _orch(),
                workers=3,
                on_done=lambda done, total, r: seen.append((done, total)),
            )
        assert sorted(r["pk"] for r in out["written"]) == [1, 2, 3, 4, 5, 6]
        assert seen == [(i, 6) for i in range(1, 7)]
        assert sorted(calls) == [1, 2, 3, 4, 5, 6]

    def test_a_stop_reaches_the_films_still_queued(self, wired):
        calls = []
        with mock.patch("ai.watch_guide._write_one", self._fake_worker(calls, 0.05)):
            out = watch_guide.write_many(
                list(range(1, 21)), _orch(), workers=2, should_stop=lambda: True
            )
        assert len(out["written"]) + len(out["stopped"]) == 20
        assert len(out["stopped"]) >= 10
        assert len(calls) == len(out["written"])

    def test_an_interrupt_stops_the_queue_instead_of_draining_it(self, wired):
        calls = []

        def interrupt(done, total, result):
            raise KeyboardInterrupt

        with (
            mock.patch("ai.watch_guide._write_one", self._fake_worker(calls, 0.05)),
            pytest.raises(KeyboardInterrupt),
        ):
            watch_guide.write_many(
                list(range(1, 41)), _orch(), workers=2, on_done=interrupt
            )
        # Two workers were mid-film; the other thirty-odd never started.
        assert len(calls) <= 6


# ------------------------------------------- declined films: search, then remember

_DECLINED = ('{"error": "I do not know this film well enough."}', {})


def _prompt():
    return Prompt.objects.get(name="watch_guide")


class TestADeclinedFilmIsLookedUp:
    def test_it_is_tried_once_more_with_web_search(self, wired):
        film = _canon_film(title="Fjord")
        with mock.patch(
            "ai.watch_guide.call_and_log", side_effect=[_DECLINED, _reply()]
        ) as m:
            guide, written = watch_guide.write_guide(
                film, _orch(), prompt=_prompt(), llm=wired
            )

        assert written is True
        assert m.call_count == 2
        first, second = m.call_args_list
        assert not first[1].get("web_tools")
        assert second[1]["web_tools"] is True
        assert "Title: Fjord" in second[0][2]
        assert "web search" in second[0][2]
        assert guide.points("case")[0] == ("Case claim 0.", "Case support 0.")
        # An editor can tell a researched guide from one written from memory.
        assert guide.written_by == watch_guide.llm_label(wired) + ", with web search"
        assert not WatchGuideDecline.objects.filter(film=film).exists()

    def test_a_film_the_model_knows_is_never_searched(self, wired):
        film = _canon_film()
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            watch_guide.write_guide(film, _orch(), prompt=_prompt(), llm=wired)
        assert m.call_count == 1
        assert not m.call_args[1].get("web_tools")

    def test_a_malformed_reply_is_not_a_reason_to_search(self, wired):
        # Search answers "I do not know this film", not "I answered badly".
        film = _canon_film()
        with (
            mock.patch(
                "ai.watch_guide.call_and_log", return_value=("garbage", {})
            ) as m,
            pytest.raises(watch_guide.GuideError),
        ):
            watch_guide.write_guide(film, _orch(), prompt=_prompt(), llm=wired)
        assert m.call_count == 1
        assert not WatchGuideDecline.objects.filter(film=film).exists()

    def test_the_search_call_says_no_more_about_the_film_and_bars_tmdb(self):
        film = FilmFactory(
            title="Stalker",
            overview="A guide leads two men into the Zone.",
            director="Andrei Tarkovsky",
        )
        text = watch_guide.build_prompt("RULES", film, research=True)
        assert "Title: Stalker" in text
        assert "the Zone" not in text
        assert "Tarkovsky" not in text
        assert "themoviedb.org" in text
        assert f"Exactly {watch_guide.POINTS} points" in text
        # The plain call carries none of the research wording.
        assert "themoviedb.org" not in watch_guide.build_prompt("RULES", film)


class TestADeclineIsRemembered:
    def test_a_film_declined_even_with_search_is_set_aside_with_the_reason(self, wired):
        film = _canon_film()
        with (
            mock.patch("ai.watch_guide.call_and_log", return_value=_DECLINED) as m,
            pytest.raises(watch_guide.GuideDeclinedError),
        ):
            watch_guide.write_guide(film, _orch(), prompt=_prompt(), llm=wired)
        assert m.call_count == 2
        assert not WatchGuide.objects.filter(film=film).exists()
        assert "do not know this film" in film.watch_guide_decline.reason

    def test_a_call_that_never_reached_the_model_is_not_remembered(self, wired):
        film = _canon_film()
        with (
            mock.patch("ai.watch_guide.call_and_log", side_effect=RuntimeError("down")),
            pytest.raises(watch_guide.GuideCallError),
        ):
            watch_guide.write_guide(film, _orch(), prompt=_prompt(), llm=wired)
        assert not WatchGuideDecline.objects.filter(film=film).exists()

    def test_a_search_call_that_fails_leaves_the_film_for_next_time(self, wired):
        film = _canon_film()
        with (
            mock.patch(
                "ai.watch_guide.call_and_log",
                side_effect=[_DECLINED, RuntimeError("search unavailable")],
            ),
            pytest.raises(watch_guide.GuideCallError),
        ):
            watch_guide.write_guide(film, _orch(), prompt=_prompt(), llm=wired)
        assert not WatchGuideDecline.objects.filter(film=film).exists()

    def test_the_next_run_does_not_pay_to_be_declined_again(self, wired, capsys):
        _canon_film(title="Unknown")
        with mock.patch("ai.watch_guide.call_and_log", return_value=_DECLINED) as m:
            call_command("write_watch_guides", "--write")
            first = capsys.readouterr()
            call_command("write_watch_guides", "--write")
            second = capsys.readouterr()

        assert m.call_count == 2  # the first run's two calls; the second made none
        assert "GUIDES_FAILED=1" in first.out
        assert "GUIDES_DECLINED=1" in first.out
        assert "GUIDES_MISSING=1" in first.out
        assert "GUIDES_WRITTEN=0" in second.out
        assert "GUIDES_FAILED=0" in second.out
        assert "GUIDES_DECLINED=1" in second.out
        assert "GUIDES_MISSING=1" in second.out
        # Alerted the once, not on every run after.
        assert InfraNotification.objects.filter(source="watch_guide").count() == 1

    def test_a_declined_film_is_not_promised_a_retry_next_run(self, wired, capsys):
        _canon_film(title="Unknown")
        with mock.patch("ai.watch_guide.call_and_log", return_value=_DECLINED):
            call_command("write_watch_guides", "--write")
        log = Log.objects.get(source="write_watch_guides")
        assert "set aside" in log.message
        assert "retried next run" not in log.message

    def test_the_count_says_how_many_are_set_aside(self, wired, capsys):
        aside, _due = _canon_film(), _canon_film()
        WatchGuideDecline.objects.create(film=aside, reason="Unknown.")
        with mock.patch("ai.watch_guide.call_and_log") as m:
            call_command("write_watch_guides")
        m.assert_not_called()
        out = capsys.readouterr().out
        assert "GUIDES_MISSING=2" in out
        assert "GUIDES_DECLINED=1" in out

    def test_it_is_tried_again_once_the_decline_has_aged_out(self, wired, capsys):
        film = _canon_film()
        old = timezone.now() - datetime.timedelta(days=watch_guide.DECLINE_DAYS + 1)
        WatchGuideDecline.objects.create(film=film, reason="Unknown.", declined_at=old)
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            call_command("write_watch_guides", "--write")
        assert m.call_count == 1
        assert WatchGuide.objects.filter(film=film).exists()
        # Written now, so there is nothing left to remember.
        assert not WatchGuideDecline.objects.filter(film=film).exists()

    def test_a_film_declined_again_is_set_aside_from_today(self, wired):
        film = _canon_film()
        old = timezone.now() - datetime.timedelta(days=watch_guide.DECLINE_DAYS + 1)
        WatchGuideDecline.objects.create(film=film, reason="Old.", declined_at=old)
        with mock.patch("ai.watch_guide.call_and_log", return_value=_DECLINED):
            call_command("write_watch_guides", "--write")
        decline = WatchGuideDecline.objects.get(film=film)
        assert decline.declined_at > old
        assert "do not know this film" in decline.reason

    def test_naming_the_film_tries_it_whatever_was_remembered(self, wired):
        film = _canon_film()
        WatchGuideDecline.objects.create(film=film, reason="Unknown.")
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            call_command("write_watch_guides", "--write", "--film", str(film.tmdb_id))
        assert m.call_count == 1
        assert WatchGuide.objects.filter(film=film).exists()
        assert not WatchGuideDecline.objects.filter(film=film).exists()

    def test_a_build_does_not_pay_for_a_film_already_set_aside(self, wired):
        aside, new = FilmFactory(title="Aside"), FilmFactory(title="New")
        WatchGuideDecline.objects.create(film=aside, reason="Unknown.")
        with mock.patch("ai.watch_guide.call_and_log", return_value=_reply()) as m:
            orch = _run_build(["Aside", "New"], [aside, new])
        assert m.call_count == 1
        assert orch.result["guides"]["written"] == 1
        assert orch.result["guides"]["failed"] == 0
        assert not WatchGuide.objects.filter(film=aside).exists()

    def test_a_build_of_only_set_aside_films_does_not_claim_they_have_guides(
        self, wired
    ):
        aside = FilmFactory(title="Aside")
        WatchGuideDecline.objects.create(film=aside, reason="Unknown.")
        with mock.patch("ai.watch_guide.call_and_log") as m:
            orch = _run_build(["Aside"], [aside])
        m.assert_not_called()
        detail = _step(orch, "guides")["detail"]
        assert "already has one" not in detail
        assert "set aside" in detail


class TestGoogleWebSearch:
    def _client(self, queries=None):
        resp = mock.Mock()
        resp.text = "written"
        resp.usage_metadata.prompt_token_count = 10
        resp.usage_metadata.candidates_token_count = 20
        cand = mock.Mock()
        cand.finish_reason = "STOP"
        cand.grounding_metadata.web_search_queries = queries
        resp.candidates = [cand]
        client = mock.Mock()
        client.models.generate_content.return_value = resp
        return client

    def test_asking_for_web_tools_turns_google_search_on(self, wired):
        from ai import integrations

        client = self._client(queries=["Fjord 2026 film", "Fjord Mungiu"])
        with mock.patch("google.genai.Client", return_value=client):
            text, meta = integrations._call_google(
                wired, "prompt", timeout=30, web_tools=True
            )
        config = client.models.generate_content.call_args[1]["config"]
        assert config.tools[0].google_search is not None
        assert text == "written"
        # What it searched for is kept, for the run's record.
        assert meta["tool_activity"] == [
            ("search", "Fjord 2026 film"),
            ("search", "Fjord Mungiu"),
        ]

    def test_a_reply_that_lists_no_queries_is_still_marked_as_searched(self, wired):
        # Seen on the first researched guides: the search ran (the replies knew
        # what the model had just said it did not) and no queries came back.
        from ai import integrations

        client = self._client(queries=None)
        with mock.patch("google.genai.Client", return_value=client):
            _text, meta = integrations._call_google(
                wired, "prompt", timeout=30, web_tools=True
            )
        assert meta["tool_activity"] == [("search", integrations._GOOGLE_NO_QUERIES)]

    def test_an_ordinary_call_has_no_search(self, wired):
        from ai import integrations

        client = self._client()
        with mock.patch("google.genai.Client", return_value=client):
            _text, meta = integrations._call_google(wired, "prompt", timeout=30)
        assert not client.models.generate_content.call_args[1].get("config")
        assert "tool_activity" not in meta
