"""Collection-build orchestration — the full async chain.

    curate A ∥ curate B  →  synthesize  →  extract films  →  resolve (TMDB)  →  create Collection

The run executes in a background daemon thread so the request returns instantly;
the build page polls ``Orchestration.progress`` for live status and renders
``Orchestration.result`` when done. Every LLM leg is logged via
``integrations.call_and_log``, so the whole run is auditable under Exchanges.

No task queue / broker is used (Celery is deferred). The trade-off: a background
thread dies if the web process restarts mid-run — acceptable while this is a
staff-only, low-volume admin action. Graduating to Django-Q2/RQ later is a
drop-in swap at ``start_collection_build_async``.
"""

import contextlib
import json
import logging
import re
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta

from django.db import close_old_connections, connection, transaction
from django.utils import timezone
from django.utils.text import slugify

from catalog import tmdb
from catalog.models import Collection, CollectionFilm, Lens

from .integrations import _trim, call_and_log
from .lenses import LENSES
from .models import LLM, Orchestration, Prompt

# Web search + a reasoning model (e.g. GPT-5.x) spend heavily on searches and
# reasoning tokens, which count toward output — 8192 truncated mid-curation.
# Raised to 32000 so each curator can propose the full 250-film spine list; the
# <=25-film collections never approach it.
_CURATION_MAX_TOKENS = 32000
_CURATION_TIMEOUT = 1200  # 20 min. Curation does live web search/fetch; the
# 250-film spine list ("Greatest Films of All Time") needs a wide window. Every
# other collection is <=25 films and finishes in a couple of minutes, so the only
# cost of this larger value is that a genuinely-hung small build fails slower.
# Provider stop reasons that mean the reply was cut off at the token limit.
_TRUNCATED_STOPS = {"incomplete", "max_tokens", "length"}
# Raised to 24000 so the final synthesized 250-film spine list isn't truncated
# (a 250-film list far exceeds the old 8192 output cap).
_SYNTHESIS_MAX_TOKENS = 24000
_SYNTHESIS_TIMEOUT = 600  # 10 min — synthesizing a 250-film list is heavier too

# A live build advances its progress at least once per leg; the longest single
# leg without an update is curation (_CURATION_TIMEOUT). If a non-terminal build's
# updated_at goes stale well past that, its worker thread is gone (the web process
# restarted or crashed mid-run) and it will never finish — so we reap it. The
# threshold sits comfortably above the slowest legit leg to avoid false positives.
_MAX_BUILD_IDLE = _CURATION_TIMEOUT + 300  # 25 minutes (auto-tracks curation)

_NON_TERMINAL_STATUSES = (
    Orchestration.Status.PENDING,
    Orchestration.Status.CURATING,
    Orchestration.Status.SYNTHESIZING,
    Orchestration.Status.RESOLVING_FILMS,
)

_STATUS_RE = re.compile(
    r"\[\[\s*STATUS:\s*(PROCEED|INSUFFICIENT)\s*\]\]", re.IGNORECASE
)
_PROGRESS_LOCK = threading.Lock()

# The ordered steps shown in the build UI.
STEPS = [
    ("curate_a", "First curator"),
    ("curate_b", "Second curator"),
    ("synthesize", "Synthesis"),
    ("resolve", "Resolving films"),
    ("create", "Building collection"),
    ("guides", "Writing Watch Guides"),
]

# The manual List flow does curation + synthesis by hand in a chat LLM and
# uploads the finished JSON — so only the last two steps run in-app.
MANUAL_STEPS = [
    ("resolve", "Resolving films"),
    ("create", "Building collection"),
    ("guides", "Writing Watch Guides"),
]


# ---------------------------------------------------------------- entry --------


def start_collection_build_async(lens, values):
    """Create the Orchestration and kick off the build in a background thread.
    ``values`` is the per-lens field dict (keys per ``LENSES``; "name" is the
    collection's name). Returns the Orchestration immediately (status pending)."""
    name = (values.get("name") or "").strip()
    context = (values.get("definition") or values.get("instructions") or "").strip()
    orch = Orchestration.objects.create(
        kind=Orchestration.Kind.COLLECTION_BUILD,
        lens=lens,
        description=f"{name} — {context}" if context else (name or "Untitled"),
        status=Orchestration.Status.PENDING,
        progress=[
            {"key": k, "label": lbl, "state": "pending", "detail": ""}
            for k, lbl in STEPS
        ],
    )

    def _spawn():
        threading.Thread(
            target=_run_build, args=(orch.pk, lens.pk, values), daemon=True
        ).start()

    # on_commit so the row is durably visible before the thread reads it (safe
    # whether or not ATOMIC_REQUESTS is on).
    transaction.on_commit(_spawn)
    return orch


def start_manual_ingest_async(lens, name, synth):
    """Manual List flow: curation + synthesis were done by hand in a chat LLM and
    the admin uploaded the finished JSON. We only resolve the films and create
    the collection — but do it in a background thread anyway, because a
    ~250-film TMDB resolution would blow the request timeout. Reuses the same
    Orchestration + build-progress/summary UI as the automated build.
    ``name`` is the collection name; ``synth`` is the parsed payload."""
    orch = Orchestration.objects.create(
        kind=Orchestration.Kind.COLLECTION_BUILD,
        lens=lens,
        description=f"{name} (manual)",
        status=Orchestration.Status.PENDING,
        progress=[
            {"key": k, "label": lbl, "state": "pending", "detail": ""}
            for k, lbl in MANUAL_STEPS
        ],
    )

    def _spawn():
        threading.Thread(
            target=_run_manual_ingest,
            args=(orch.pk, lens.pk, name, synth),
            daemon=True,
        ).start()

    transaction.on_commit(_spawn)
    return orch


# ---------------------------------------------------------- thread wrapper -----


def _run_manual_ingest(orch_pk, lens_pk, name, synth):
    close_old_connections()
    try:
        orch = Orchestration.objects.get(pk=orch_pk)
        lens = Lens.objects.get(pk=lens_pk)
        _resolve_and_create(orch, lens, name, synth)
    except BuildCanceledError:
        pass  # editor killed it; the FAILED status + cancel message already stand
    except Exception as exc:
        try:
            orch = Orchestration.objects.get(pk=orch_pk)
            _fail(orch, f"Unexpected error: {type(exc).__name__}: {_trim(str(exc))}")
        except Exception:
            pass
    finally:
        connection.close()


def _run_build(orch_pk, lens_pk, values):
    close_old_connections()
    try:
        orch = Orchestration.objects.get(pk=orch_pk)
        lens = Lens.objects.get(pk=lens_pk)
        _build(orch, lens, values)
    except BuildCanceledError:
        pass  # editor killed it; the FAILED status + cancel message already stand
    except Exception as exc:
        try:
            orch = Orchestration.objects.get(pk=orch_pk)
            _fail(orch, f"Unexpected error: {type(exc).__name__}: {_trim(str(exc))}")
        except Exception:
            pass
    finally:
        connection.close()


# ----------------------------------------------------------------- stages ------


def _build(orch, lens, values):
    cfg = LENSES.get(lens.slug)
    if not cfg:
        return _fail(orch, f"No build config is registered for the '{lens.slug}' lens.")
    family = cfg["family"]
    name = (values.get("name") or "").strip()

    try:
        curation = Prompt.objects.get(name=f"{family}_curation")
        synthesis = Prompt.objects.get(name=f"{family}_synthesis")
    except Prompt.DoesNotExist as exc:
        return _fail(orch, f"A required prompt is missing: {exc}")

    curator_a, curator_b = curation.primary_llm, curation.secondary_llm
    synth_llm = synthesis.primary_llm
    if not (curator_a and curator_b):
        return _fail(
            orch, f"{family}_curation needs two curators (primary + secondary LLM)."
        )
    if not synth_llm:
        return _fail(orch, f"{family}_synthesis has no primary LLM set.")

    prompt_text = _fill_prompt(curation.body, lens, values)

    # ---- Stage 1: two curators, in parallel ----
    _set_status(orch, Orchestration.Status.CURATING)
    _set_step(
        orch,
        "curate_a",
        "running",
        detail=f"Curating with {_llm_label(curator_a)}…",
        label=f"First curator — {_llm_label(curator_a)}",
    )
    _set_step(
        orch,
        "curate_b",
        "running",
        detail=f"Curating with {_llm_label(curator_b)}…",
        label=f"Second curator — {_llm_label(curator_b)}",
    )

    results = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = {
            pool.submit(_curate_one, orch.pk, curator_a.pk, prompt_text): "curate_a",
            pool.submit(_curate_one, orch.pk, curator_b.pk, prompt_text): "curate_b",
        }
        for fut in as_completed(futs):
            key = futs[fut]
            try:
                reply, status, reason, stop = fut.result()
                results[key] = {
                    "reply": reply,
                    "status": status,
                    "reason": reason,
                    "stop": stop,
                }
                if status == "insufficient":
                    _set_step(
                        orch, key, "error", detail=f"Reported not enough info: {reason}"
                    )
                elif stop in _TRUNCATED_STOPS:
                    _set_step(
                        orch,
                        key,
                        "error",
                        detail="Response was cut off at the token limit.",
                    )
                else:
                    _set_step(orch, key, "done", detail="Proposal received.")
            except Exception as exc:
                results[key] = {"error": f"{type(exc).__name__}: {_trim(str(exc))}"}
                _set_step(orch, key, "error", detail=results[key]["error"])

    names = {"curate_a": "first", "curate_b": "second"}
    errored = [k for k, v in results.items() if v.get("error")]
    if errored:
        detail = "; ".join(
            f"{names[k]} curator — {results[k]['error']}" for k in errored
        )
        return _fail(
            orch, f"A curator failed and the two-way synthesis can't proceed. {detail}"
        )

    truncated = [k for k, v in results.items() if v.get("stop") in _TRUNCATED_STOPS]
    if truncated:
        who = " and ".join(names[k] for k in truncated)
        return _fail(
            orch,
            f"The {who} curator's response was cut off at the token limit before it finished — its proposal is incomplete. Raise the curation token cap and try again.",
        )

    def _usable(v):
        return v.get("status") == "proceed" or (
            v.get("status") is None and (v.get("reply") or "").strip()
        )

    if not all(_usable(v) for v in results.values()):
        reasons = [
            v.get("reason")
            for v in results.values()
            if v.get("status") == "insufficient" and v.get("reason")
        ]
        why = (
            "; ".join(reasons)
            if reasons
            else "the description wasn't enough to build a real collection from"
        )
        return _reject(orch, why)

    # ---- Stage 2: synthesis (returns structured JSON: fields + film list) ----
    _set_status(orch, Orchestration.Status.SYNTHESIZING)
    _set_step(
        orch,
        "synthesize",
        "running",
        detail=f"Reconciling both proposals with {_llm_label(synth_llm)}…",
        label=f"Synthesis — {_llm_label(synth_llm)}",
    )

    synth_text = _fill_prompt(synthesis.body, lens, values)
    synth_text = synth_text.replace(
        "{{ATTEMPT_A}}", _strip_status(results["curate_a"]["reply"])
    )
    synth_text = synth_text.replace(
        "{{ATTEMPT_B}}", _strip_status(results["curate_b"]["reply"])
    )
    try:
        raw, _meta = call_and_log(
            orch,
            synth_llm,
            synth_text,
            max_tokens=_SYNTHESIS_MAX_TOKENS,
            timeout=_SYNTHESIS_TIMEOUT,
        )
    except Exception as exc:
        _set_step(
            orch,
            "synthesize",
            "error",
            detail=f"{type(exc).__name__}: {_trim(str(exc))}",
        )
        return _fail(orch, f"Synthesis failed: {type(exc).__name__}: {_trim(str(exc))}")
    try:
        synth = _parse_synthesis(raw)
    except Exception as exc:
        _set_step(
            orch, "synthesize", "error", detail=f"Malformed result: {_trim(str(exc))}"
        )
        return _fail(
            orch,
            f"Synthesis didn't return the expected structured result: {_trim(str(exc))}",
        )
    _set_step(
        orch,
        "synthesize",
        "done",
        detail=f"Write-up + {len(synth['films'])}-film selection produced.",
    )

    return _resolve_and_create(orch, lens, name, synth)


def _resolve_and_create(orch, lens, name, synth):
    """Resolve ``synth['films']`` against TMDB and create the Collection + its
    memberships, then finish the run. Shared by the automated build (``_build``,
    right after synthesis) and the manual JSON-upload ingest
    (``_run_manual_ingest``). Assumes ``orch.progress`` carries the 'resolve' and
    'create' steps. ``synth`` is the parsed payload
    (short_description / description / films / sources)."""
    # ---- Stage 3: resolve the film list against TMDB ----
    _set_status(orch, Orchestration.Status.RESOLVING_FILMS)
    wanted = synth["films"]
    _set_step(
        orch, "resolve", "running", detail=f"Matching {len(wanted)} films to TMDB…"
    )

    resolved, unresolved, shorts = [], [], []
    asked_for = {}  # film pk -> the wanted-film dict, for the mismatch report
    for i, fw in enumerate(wanted, 1):
        year = fw.get("year")
        label = fw["title"] + (f" ({year})" if year else "")
        _set_step(
            orch,
            "resolve",
            "running",
            detail=f"Matching film {i} of {len(wanted)}: {label}",
        )
        try:
            film, created = _resolve_film(fw)
        except Exception:
            film, created = None, False
        if film and film.is_short:
            # The canon holds features only. Left out here, by name, rather
            # than refused at the save and taking the whole build down.
            shorts.append(film)
        elif film:
            resolved.append((film, created, fw.get("justification")))
            asked_for[film.pk] = fw
        else:
            unresolved.append(fw)
    tail = f", {len(unresolved)} couldn't be matched" if unresolved else ""
    if shorts:
        tail += f", {len(shorts)} left out as short films"
    _set_step(
        orch,
        "resolve",
        "done",
        detail=f"{len(resolved)} of {len(wanted)} films resolved{tail}.",
    )

    # ---- Stage 4: create the collection ----
    _bail_if_canceled(orch)  # last checkpoint — never create a collection after a kill
    _set_step(orch, "create", "running", detail="Saving the collection and its films…")
    try:
        with transaction.atomic():
            # icon_svg is deliberately omitted — Collection.save() mints the
            # mosaic from the slug (see catalog.mosaic). sources is [] for
            # Movements; other lenses' synthesis prompts will populate it.
            collection = Collection.objects.create(
                lens=lens,
                name=name,
                slug=_unique_slug(lens, name),
                description=synth["description"],
                short_description=synth["short_description"],
                sources=synth["sources"],
            )
            for film, _created, just in resolved:
                CollectionFilm.objects.get_or_create(
                    collection=collection,
                    film=film,
                    defaults={"justification": just or None},
                )
    except Exception as exc:
        _set_step(
            orch, "create", "error", detail=f"{type(exc).__name__}: {_trim(str(exc))}"
        )
        return _fail(
            orch,
            f"Couldn't save the collection: {type(exc).__name__}: {_trim(str(exc))}",
        )

    _record_collection_created(collection)

    orch.collection = collection
    orch.result = {
        "collection_id": collection.pk,
        "collection_name": collection.name,
        "films": [
            {
                "film_id": f.pk,
                "title": f.title,
                "year": f.release_date.year if f.release_date else None,
                "tmdb_id": f.tmdb_id,
                "created": created,
                # What we ASKED for, plus a flag when the match doesn't look like
                # it — so a wrong pick is visible in the build summary instead of
                # quietly entering the canon.
                "asked": _asked_label(asked_for.get(f.pk)),
                "suspect": _is_suspect_match(asked_for.get(f.pk), f),
            }
            for f, created, _just in resolved
        ],
        "unresolved": [
            {"title": fw["title"], "year": fw.get("year")} for fw in unresolved
        ],
        "shorts": [
            {
                "title": f.title,
                "year": f.release_date.year if f.release_date else None,
                "tmdb_id": f.tmdb_id,
                "runtime": f.runtime,
            }
            for f in shorts
        ],
    }
    _set_step(
        orch,
        "create",
        "done",
        detail=f"Collection created with {len(resolved)} film(s).",
    )
    # The collection exists from here on, so the run is tied to it BEFORE the
    # guides are written: that stage can take a while, and a run that dies in
    # it must still point at the collection it made.
    orch.save(update_fields=["collection", "result", "updated_at"])

    # ---- Stage 5: write each film's Watch Guide ----
    orch.result["guides"] = _write_watch_guides(orch, [f for f, _c, _j in resolved])

    # A kill that landed during the guides stage set FAILED and a message; the
    # collection exists, so the run ends COMPLETED and that message goes.
    orch.status = Orchestration.Status.COMPLETED
    orch.error = ""
    orch.save(update_fields=["result", "status", "error", "updated_at"])
    return orch


# ---------------------------------------------------------- worker + helpers ---

logger = logging.getLogger(__name__)


def _write_watch_guides(orch, films):
    """Write a Watch Guide for each of the new collection's films that has none
    (``ai.watch_guide``), and return the tally for the build summary.

    The collection is already saved, so nothing here may fail the build — a
    film left without a guide is picked up by ``write_watch_guides`` later.
    Failures go to the staff alert feed instead. A kill stops the films not yet
    started but does not raise: the collection it would be "cancelling" exists.
    """
    tally = {"written": 0, "skipped": 0, "failed": 0, "stopped": 0, "note": ""}
    try:
        from catalog.models import Film

        from . import watch_guide

        _set_step(orch, "guides", "running", detail="Checking which films need one…")
        mine = Film.objects.filter(pk__in=[f.pk for f in films])
        # Not the films the model declined lately: asking again would be paid
        # for and declined again.
        pks = list(watch_guide.films_to_write(mine).values_list("pk", flat=True))
        aside = watch_guide.films_set_aside(mine).count()
        tally["skipped"] = len(films) - len(pks)
        if not pks:
            detail = "Every film already has one."
            if aside:
                detail = (
                    f"Nothing to write: {aside} film(s) the model declined "
                    "before are set aside."
                )
            _set_step(orch, "guides", "done", detail=detail)
            return tally

        def progress(done, total, result):
            # Also what keeps updated_at moving, so the stall reaper sees a
            # long batch as alive.
            _set_step(
                orch,
                "guides",
                "running",
                detail=f"Guide {done} of {total}: {_trim(result['title'], 60)}",
            )

        def killed():
            orch.refresh_from_db(fields=["status"])
            return orch.status == Orchestration.Status.FAILED

        try:
            out = watch_guide.write_many(
                pks, orch, on_done=progress, should_stop=killed
            )
        except watch_guide.GuideError as exc:
            # Not configured (no key, no prompt): one message, nothing attempted.
            tally["note"] = str(exc)
            _set_step(orch, "guides", "done", detail=f"Skipped — {exc}")
            return tally

        tally["skipped"] += len(out["skipped"])
        for key in ("written", "failed", "stopped"):
            tally[key] = len(out[key])
        detail = f"Wrote {tally['written']} guide(s)."
        if tally["failed"]:
            detail += f" {tally['failed']} could not be written."
            sample = "; ".join(
                f"{r['title']}: {r.get('error', '')}" for r in out["failed"][:5]
            )
            _notify_guide_failures(orch, tally["failed"], sample)
        if tally["stopped"]:
            detail += f" {tally['stopped']} not started."
        if out.get("gave_up"):
            tally["note"] = "Stopped early: the model could not be reached."
        _set_step(orch, "guides", "error" if tally["failed"] else "done", detail=detail)
    except Exception as exc:
        logger.exception("Watch guide stage failed for build %s", orch.pk)
        tally["note"] = f"{type(exc).__name__}: {_trim(str(exc))}"
        with contextlib.suppress(Exception):
            _set_step(orch, "guides", "error", detail=tally["note"])
            _notify_guide_failures(orch, len(films), tally["note"])
    return tally


def _notify_guide_failures(orch, count, detail):
    """Best-effort staff alert that some guides were not written."""
    with contextlib.suppress(Exception):
        from ops.models import InfraNotification

        InfraNotification.push(
            f"{count} Watch Guide(s) could not be written"
            if isinstance(count, int)
            else "Watch Guides were left unwritten",
            f"{detail}\n\nRun `write_watch_guides --write` to try them again. A "
            "film the model declined is set aside and is only tried when named "
            "with `--film <tmdb_id>`.",
            source="watch_guide",
            level="warning",
            related_pk=orch.pk,
        )


def _record_collection_created(collection):
    """What follows a collection's films being written: the scoring/ledger sync
    and the badge art. Neither may fail the build — a stale score is repairable
    via recompute — and they are independent: the art is minted whether or not
    the sync succeeded, since the create-time art lists no films.
    """
    synced = False
    try:
        from scoring.mutations import sync_collection_created

        sync_collection_created(collection, actor=None)
        synced = True
    except Exception:
        logger.exception("Scoring sync failed for collection %s", collection.pk)
    if not synced:  # the sync re-mints on success
        try:
            from catalog.badge import mint

            mint(collection)
        except Exception:
            logger.exception("Badge mint failed for collection %s", collection.pk)


def _curate_one(orch_pk, llm_pk, prompt_text):
    """Runs in a pool thread: one curator call. Returns (reply, status, reason).
    Manages its own DB connection."""
    close_old_connections()
    try:
        orch = Orchestration.objects.get(pk=orch_pk)
        llm = LLM.objects.get(pk=llm_pk)
        reply, meta = call_and_log(
            orch,
            llm,
            prompt_text,
            max_tokens=_CURATION_MAX_TOKENS,
            timeout=_CURATION_TIMEOUT,
            web_tools=True,
        )
        status, reason = _parse_status(reply)
        return reply, status, reason, (meta.get("stop_reason") or "")
    finally:
        connection.close()


def _parse_synthesis(raw):
    """Parse the synthesis leg's JSON into the collection payload. Raises
    ValueError on anything unusable so the caller can fail the run cleanly."""
    obj = _parse_json_object(raw)
    if obj.get("error"):
        raise ValueError(
            f"synthesis flagged an incomplete input: {_trim(str(obj['error']))}"
        )

    short = str(obj.get("short_description") or "").strip()[:150]
    desc = _clean_description_html(str(obj.get("description") or "").strip())
    films = []
    for d in obj.get("films") or []:
        if isinstance(d, dict) and d.get("title"):
            films.append(
                {
                    "title": str(d["title"]).strip(),
                    "year": _int_or_none(d.get("year")),
                    # Optional exact TMDB movie id. When present it PINS the
                    # match, bypassing title search entirely — the escape hatch
                    # for ambiguous titles ("Salesman", "Dreams", "The Class")
                    # where search's best guess can't be trusted.
                    "tmdb_id": _id_or_none(d.get("tmdb_id")),
                    "justification": str(d["justification"]).strip()
                    if d.get("justification")
                    else None,
                }
            )
    sources = []
    for s in obj.get("sources") or []:
        if isinstance(s, dict) and s.get("name"):
            sources.append(
                {"name": str(s["name"]).strip(), "url": str(s.get("url") or "").strip()}
            )

    missing = [
        n
        for n, v in (
            ("description", desc),
            ("short_description", short),
            ("films", films),
        )
        if not v
    ]
    if missing:
        raise ValueError("missing " + ", ".join(missing))
    return {
        "short_description": short,
        "description": desc,
        "films": films,
        "sources": sources,
    }


# ------------------------------------------------------------- manual flow -----


def build_manual_prompts(lens, values):
    """Return ``(curation_text, synthesis_text)`` for the manual List flow, each
    filled with the form ``values`` (name / film_count / definition / sources).
    The synthesis body keeps its ``{{ATTEMPT_A}}`` / ``{{ATTEMPT_B}}`` markers —
    the admin pastes the two curation outputs there by hand. Raises
    ``Prompt.DoesNotExist`` if the manual prompts aren't seeded."""
    curation = Prompt.objects.get(name="lists_manual_curation")
    synthesis = Prompt.objects.get(name="lists_manual_synthesis")
    return (
        _fill_prompt(curation.body, lens, values),
        _fill_prompt(synthesis.body, lens, values),
    )


def parse_manual_list_json(raw):
    """Parse an uploaded manual-List JSON file into ``(name, synth)``. Reuses the
    exact same validation as the automated synthesis leg (``_parse_synthesis``),
    plus a required top-level ``name`` (the automated flow gets the name from the
    form; the manual file is self-contained). Raises ``ValueError`` on anything
    unusable so the caller can surface a clean message."""
    obj = _parse_json_object(raw)
    name = str(obj.get("name") or "").strip()
    if not name:
        raise ValueError('the JSON is missing a top-level "name".')
    synth = _parse_synthesis(raw)
    return name, synth


def _asked_label(fw):
    """ "Title (year)" as requested, for the build summary."""
    if not fw:
        return ""
    year = fw.get("year")
    return fw["title"] + (f" ({year})" if year else "")


def _is_suspect_match(fw, film):
    """True when the ingested film doesn't convincingly match what was asked for.

    Not an error — just a "look at this one" flag for the build summary, so a
    wrong pick (the "Salesman" → "Star Spangled Salesman" class of bug) is caught
    by a human at review time rather than months later. A pinned ``tmdb_id`` is
    exact by definition and never suspect.
    """
    if not fw or fw.get("tmdb_id"):
        return False
    want, got = _norm_title(fw["title"]), _norm_title(film.title)
    if want != got:
        return True
    year = fw.get("year")
    return bool(
        year and film.release_date and abs(film.release_date.year - int(year)) > 1
    )


def _norm_title(s):
    """Casefolded, accent- and punctuation-free title, for comparing candidates."""
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    s = s.lower().replace("&", "and")
    # Drop a leading article so "The Class" and "Class" compare equal.
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return re.sub(r"^(the|a|an|le|la|les|el|il|un|une) ", "", s)


def _score_hit(hit, title, year):
    """Rank a TMDB search hit against what we asked for. Higher is better.

    TMDB's own relevance order is NOT reliable for short/generic titles — it will
    happily return "Star Spangled Salesman" ahead of "Salesman", or a 2024
    documentary *about* a film ahead of the film. So we score explicitly on the
    things that actually matter: an exact title match, closeness of release year,
    and popularity only as a tiebreak.
    """
    want = _norm_title(title)
    cand = _norm_title(hit.get("title"))
    orig = _norm_title(hit.get("original_title"))
    score = 0.0
    if want in (cand, orig):
        score += 100  # exact title match dominates everything else
    elif cand.startswith(want) or orig.startswith(want):
        score += 25
    elif want in cand or want in orig:
        score += 10
    else:
        # A hit whose title merely CONTAINS our words (the "…: The Film That
        # Shocked France" case) is actively suspect — penalise the extra words.
        score -= 5
    # Extra words beyond what we asked for are a bad sign for a generic title.
    extra = max(0, len(cand.split()) - len(want.split()))
    score -= 2.0 * extra

    hit_year = (hit.get("release_date") or "")[:4]
    if year and hit_year.isdigit():
        delta = abs(int(hit_year) - int(year))
        if delta == 0:
            score += 40
        elif delta <= 1:
            score += 25
        elif delta <= 3:
            score += 8
        else:
            score -= 3.0 * min(delta, 20)  # a 50-years-off match is almost never right
    score += min(hit.get("popularity") or 0, 50) / 50.0  # tiebreak only
    return score


def _resolve_film(fw):
    """Resolve a wanted film to a TMDB movie and ingest it.

    Returns ``(Film, created)`` or ``(None, False)`` if unmatched/uningestable.

    Resolution order:
      1. An explicit ``tmdb_id`` on the wanted film — an exact pin, no guessing.
         This is the escape hatch for ambiguous titles (see the manual-list upload
         contract), and it is ALWAYS trusted over search.
      2. Otherwise search TMDB and pick the BEST-SCORING hit (``_score_hit``),
         not simply the first one — first-hit matching is what previously ingested
         "Star Spangled Salesman" for "Salesman".
    """
    pinned = fw.get("tmdb_id")
    if pinned:
        try:
            return tmdb.sync_film(int(pinned))
        except (TypeError, ValueError):
            return None, False

    title, year = fw["title"], fw.get("year")
    hits = tmdb.search_movie(title, year)
    if year:
        # Also consider unfiltered results: TMDB's year filter matches the primary
        # release date, which can be a year off for festival titles.
        hits = list(hits) + list(tmdb.search_movie(title))
    if not hits:
        return None, False
    seen, unique = set(), []
    for h in hits:
        if h.get("id") not in seen:
            seen.add(h.get("id"))
            unique.append(h)
    best = max(unique, key=lambda h: _score_hit(h, title, year))
    return tmdb.sync_film(
        best["id"]
    )  # raises TMDBError if no release date → caught upstream


def _unique_slug(lens, name):
    base = (slugify(name) or "collection")[:50]
    slug, i = base, 2
    while Collection.objects.filter(lens=lens, slug=slug).exists():
        suffix = f"-{i}"
        slug = base[: 50 - len(suffix)] + suffix
        i += 1
    return slug


def _fill_prompt(body, lens, values):
    """Substitute this lens's field placeholders (from LENSES) plus the shared
    ``{{OPTIONAL_INSTRUCTIONS}}`` slot and ``{{LENS}}`` (used by the movement
    prompts). Fields with no placeholder (e.g. "instructions") are skipped here."""
    body = body.replace("{{LENS}}", lens.name)
    for f in LENSES[lens.slug]["fields"]:
        if f.get("placeholder"):
            body = body.replace(f["placeholder"], values.get(f["key"], ""))
    body = body.replace(
        "{{OPTIONAL_INSTRUCTIONS}}", _instructions_block(values.get("instructions", ""))
    )
    return body


def _instructions_block(text):
    text = (text or "").strip()
    if not text:
        return ""
    return (
        "\n\nAdditional instructions from the editor — honor these where they "
        "apply, but never at the expense of the criteria above:\n" + text
    )


def _llm_label(llm):
    return f"{llm.get_platform_display()} ({llm.model})"


def _parse_status(text):
    m = _STATUS_RE.search(text or "")
    if not m:
        return None, ""
    if m.group(1).upper() == "PROCEED":
        return "proceed", ""
    tail = (text[m.end() :]).strip()
    return "insufficient", (tail.splitlines()[0].strip(" —-:.") if tail else "")


def _strip_status(reply):
    m = _STATUS_RE.search(reply or "")
    if not m:
        return (reply or "").strip()
    after = reply[m.end() :].lstrip("\n").strip()
    return after or (reply or "").strip()


def _parse_json_object(text):
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\n?", "", t)
    t = re.sub(r"\n?```$", "", t).strip()
    i, j = t.find("{"), t.rfind("}")
    if i == -1 or j == -1 or j < i:
        raise ValueError("no JSON object found in the synthesis reply")
    # strict=False tolerates raw newlines/tabs inside string values, which models
    # commonly emit (e.g. real paragraph breaks in "description").
    obj = json.loads(t[i : j + 1], strict=False)
    if not isinstance(obj, dict):
        raise ValueError("synthesis reply was not a JSON object")
    return obj


def _int_or_none(v):
    """A YEAR from loose LLM output — hence the 4-char clamp ("1960-01-01" → 1960).
    Do NOT use for other numbers; see ``_id_or_none``."""
    try:
        return int(str(v)[:4])
    except (TypeError, ValueError):
        return None


def _id_or_none(v):
    """A whole positive integer id (e.g. a TMDB movie id), unclamped — the year
    parser above would silently truncate 27375 to 2737."""
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


# The description is LLM-authored HTML rendered on public pages (via the
# |markdown filter, which passes inline HTML through). This is a *light*
# defensive pass — not a full sanitizer: it strips script-ish blocks and inline
# event handlers, neutralizes dangerous href schemes, and forces every link to
# open in a new tab with noopener. For stronger guarantees, add bleach/nh3.
_A_TAG_RE = re.compile(r"<a\b([^>]*)>", re.IGNORECASE)
_SCRIPTISH_RE = re.compile(
    r"<\s*(script|style|iframe|object|embed)\b.*?<\s*/\s*\1\s*>",
    re.IGNORECASE | re.DOTALL,
)
_ON_ATTR_RE = re.compile(
    r"""\son\w+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE
)
_BAD_HREF_RE = re.compile(
    r"""(href\s*=\s*['"]?)\s*(?:javascript|data|vbscript):""", re.IGNORECASE
)
_A_TARGET_RE = re.compile(
    r"""\s*\btarget\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE
)
_A_REL_RE = re.compile(r"""\s*\brel\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)""", re.IGNORECASE)


def _clean_description_html(html):
    html = html or ""
    html = _SCRIPTISH_RE.sub("", html)
    html = _ON_ATTR_RE.sub("", html)
    html = _BAD_HREF_RE.sub(r"\1#", html)

    def _fix_anchor(m):
        attrs = _A_TARGET_RE.sub("", m.group(1))
        attrs = _A_REL_RE.sub("", attrs)
        return f'<a{attrs} target="_blank" rel="noopener noreferrer">'

    return _A_TAG_RE.sub(_fix_anchor, html)


# ------------------------------------------------------- progress + terminal ---


class BuildCanceledError(Exception):
    """Raised inside a build thread when an editor has killed the job (its status
    was flipped to FAILED from outside). Lets the thread unwind at the next stage
    boundary instead of running to completion / creating a collection."""


def _bail_if_canceled(orch):
    """Re-read the row and abort the build if an editor killed it. Called at each
    stage boundary — the honest limit is that a leg already parked in a long LLM
    call only unwinds once that call returns (it can't be interrupted mid-flight),
    but no collection is ever created after a kill."""
    orch.refresh_from_db(fields=["status"])
    if orch.status == Orchestration.Status.FAILED:
        raise BuildCanceledError()


def _set_status(orch, status):
    _bail_if_canceled(orch)  # don't advance a job an editor just killed
    orch.status = status
    orch.save(update_fields=["status", "updated_at"])


def _set_step(orch, key, state=None, detail=None, label=None):
    with _PROGRESS_LOCK:
        orch.refresh_from_db(fields=["progress"])
        for s in orch.progress:
            if s["key"] == key:
                if state is not None:
                    s["state"] = state
                if detail is not None:
                    s["detail"] = detail
                if label is not None:
                    s["label"] = label
        orch.save(update_fields=["progress", "updated_at"])


def _notify_infra_failure(orch, message):
    """Surface a failed AI job to staff via the ops infra-notifications feed.
    Best-effort — a notification hiccup must never mask the original failure, so
    the whole thing is wrapped and swallowed."""
    try:
        from ops.models import InfraNotification

        label = ""
        if orch.description:
            label = orch.description.strip().splitlines()[0][:80]
        kind = orch.get_kind_display() if orch.kind else "AI job"
        title = f"{kind} failed: {label}" if label else f"{kind} failed"
        InfraNotification.push(
            title=title,
            message=message or "",
            source=orch.kind or "",
            related_pk=orch.pk,
        )
    except Exception:
        pass


def _fail(orch, message):
    orch.status = Orchestration.Status.FAILED
    orch.error = message
    orch.save(update_fields=["status", "error", "updated_at"])
    _notify_infra_failure(orch, message)
    return orch


def _reject(orch, message):
    orch.status = Orchestration.Status.REJECTED
    orch.error = message
    orch.save(update_fields=["status", "error", "updated_at"])
    return orch


# --------------------------------------------------------------- watchdog ------

_STALLED_MESSAGE = (
    "This build stalled and was ended automatically. The server most likely "
    "restarted mid-run (a deploy, or an edit that reloaded the dev server), which "
    "kills the background job. Nothing was saved — just start the build again."
)

_GUIDES_STOPPED_MESSAGE = (
    "Guide writing was stopped by an editor. The collection was already created "
    "and is kept; films without a Watch Guide are picked up by "
    "write_watch_guides."
)
_GUIDES_INTERRUPTED_NOTE = (
    "Interrupted — the server restarted while Watch Guides were being written. "
    "The collection was already created."
)
_CANCELED_MESSAGE = (
    "This build was cancelled by an editor. Its worker stops at the next stage "
    "boundary and no collection is created — just start the build again if you "
    "still want it. (A leg already deep in a long model call keeps running until "
    "that call returns, but it can no longer produce a collection.)"
)


def cancel_build(pk):
    """Kill a running collection-build: flip its non-terminal status to FAILED so
    the worker thread unwinds at its next checkpoint (see ``_bail_if_canceled``)
    and the UI stops spinning immediately. No-op (returns False) if the build is
    already terminal. Returns True if it cancelled a live build."""
    orch = Orchestration.objects.filter(
        pk=pk, status__in=_NON_TERMINAL_STATUSES
    ).first()
    if orch is None:
        return False
    # Once the collection exists the only thing left running is guide writing,
    # and "no collection is created" would be false — an editor acting on it
    # would build the collection a second time.
    made = orch.collection_id is not None
    for s in orch.progress or []:
        if s.get("state") == "running":
            s["state"] = "error"
            s["detail"] = "Stopped by an editor." if made else "Cancelled by an editor."
    orch.status = Orchestration.Status.FAILED
    orch.error = _GUIDES_STOPPED_MESSAGE if made else _CANCELED_MESSAGE
    orch.save(update_fields=["progress", "status", "error", "updated_at"])
    return True


def reap_stalled_builds(pk=None):
    """Fail any collection-build whose worker thread has vanished, detected as a
    non-terminal status that hasn't advanced in ``_MAX_BUILD_IDLE`` seconds. This
    is the recovery net for the background-thread model: without it an interrupted
    build spins in the UI forever. Safe to call from any request path (cheap,
    idempotent). Pass ``pk`` to check just one build. Returns the count reaped."""
    cutoff = timezone.now() - timedelta(seconds=_MAX_BUILD_IDLE)
    qs = Orchestration.objects.filter(
        kind=Orchestration.Kind.COLLECTION_BUILD,
        status__in=_NON_TERMINAL_STATUSES,
        updated_at__lt=cutoff,
    )
    if pk is not None:
        qs = qs.filter(pk=pk)

    reaped = 0
    for orch in qs:
        if orch.collection_id is not None:
            # It died in the guides stage: the collection is live, so this is a
            # finished build with guides still to write — never "nothing was
            # saved", which invites building it twice.
            for s in orch.progress or []:
                if s.get("state") == "running":
                    s["state"] = "error"
                    s["detail"] = "Interrupted — the server restarted."
            result = dict(orch.result or {})
            result["guides"] = {
                "written": 0,
                "skipped": 0,
                "failed": 0,
                "stopped": 0,
                **(result.get("guides") or {}),
                "note": _GUIDES_INTERRUPTED_NOTE,
            }
            orch.result = result
            orch.status = Orchestration.Status.COMPLETED
            orch.error = ""
            orch.save(
                update_fields=["progress", "result", "status", "error", "updated_at"]
            )
            _notify_guide_failures(orch, "Some", _GUIDES_INTERRUPTED_NOTE)
            reaped += 1
            continue
        for s in orch.progress or []:
            if s.get("state") == "running":
                s["state"] = "error"
                s["detail"] = "Interrupted — the server restarted mid-build."
        orch.status = Orchestration.Status.FAILED
        orch.error = _STALLED_MESSAGE
        orch.save(update_fields=["progress", "status", "error", "updated_at"])
        _notify_infra_failure(orch, _STALLED_MESSAGE)
        reaped += 1
    return reaped
