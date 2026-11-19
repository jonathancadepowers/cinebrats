"""Writing a film's Watch Guide: The Case and The Briefing.

One call per film. The seeded, editable ``watch_guide`` Prompt holds the voice
and the rules; the film and the output contract are appended here, so editing
the prompt in ``/admin → Prompts`` changes how guides read without a deploy and
cannot break the shape the page depends on.

Two callers, one path:

* the collection build (``ai.pipeline``), which writes guides for a new
  collection's films once the collection exists, and
* the ``write_watch_guides`` command, which backfills every canon film that has
  none.

Both go through ``write_many``. A guide is written ONCE per film — a film that
already has one is skipped — so a film arriving in its fifth collection costs
nothing, and a run that dies part-way is simply run again.

What is sent to the model about a film is its title, its year and the names of
the CineBrats collections it belongs to. Nothing from TMDB's descriptive data
(the overview, the credits) goes out: the model writes from what it knows of the
film, and is told to decline when it does not know it well enough.

A film it declines is tried ONCE more with web search switched on, so a film
newer than the model, or too obscure for it, can still be written from what
reliable sources say. A film it declines even then is remembered
(``catalog.WatchGuideDecline``) and left alone for ``DECLINE_DAYS``: asking
again tomorrow would be paid for and declined again.
"""

import datetime
import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from django.db import IntegrityError, close_old_connections, connection
from django.utils import timezone

from .integrations import _trim, call_and_log  # call_and_log is patched in tests

logger = logging.getLogger(__name__)

PROMPT_NAME = "watch_guide"
SECTIONS = ("case", "briefing")
POINTS = 5  # per section — the page is designed around five

# One film's ten short points are a few hundred words. The ceiling is generous
# because a reasoning model spends output tokens thinking before it writes.
_MAX_TOKENS = 6000
# Seconds, per film. Long on purpose: it is there to catch a call that has
# stalled, not one that is slow. A model that reasons at length went past three
# minutes on about one film in six, and each of those was cut off, paid for and
# then tried again.
_TIMEOUT = 600
DEFAULT_WORKERS = 4

# A claim is a line, its support a sentence or two. Anything far outside that is
# the model ignoring the brief, and is refused rather than squeezed onto a page
# laid out for short text.
_LEAD_MAX = 140
_TEXT_MAX = 700


class GuideError(Exception):
    """A guide could not be written. The message is safe to show an editor."""


class GuideCallError(GuideError):
    """The model could not be reached at all — a fault of the provider or the
    network, not of this film. Enough of these in a row stops a batch."""


class GuideDeclinedError(GuideError):
    """The model said it does not know this film well enough to write about
    it. ``reason`` is its own sentence saying why."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(f"The model declined: {reason}")


# How long a film the model declined — even after looking it up — is left
# alone. Long enough that asking again is not money spent on the same answer,
# short enough that a newer model gets its turn at a recent film.
DECLINE_DAYS = 90


# How many films in a row may fail to REACH the model before a batch gives up.
# A film the model declines or answers badly does not count: that is about the
# film. This is about an outage, where carrying on means hours of timeouts.
_MAX_CALL_FAILURES_IN_A_ROW = 6


# ------------------------------------------------------------ configuration ---


def configuration():
    """``(prompt, llm)`` for guide writing, or raise ``GuideError`` saying what
    is missing — checked before any film is attempted, so a missing key is one
    clear message and not a failure per film."""
    from .models import Prompt

    prompt = (
        Prompt.objects.filter(name=PROMPT_NAME).select_related("primary_llm").first()
    )
    if prompt is None:
        raise GuideError(f"The '{PROMPT_NAME}' prompt is missing — run migrate.")
    llm = prompt.primary_llm
    if llm is None:
        raise GuideError(f"The '{PROMPT_NAME}' prompt has no LLM set.")
    if not llm.api_key:
        raise GuideError(
            f"No API key is stored for {llm.get_platform_display()} — add one "
            "in /admin → LLMs."
        )
    return prompt, llm


def llm_label(llm):
    return f"{llm.get_platform_display()} ({llm.model})"


# ------------------------------------------------------------------- prompt ---

_CONTRACT = """
OUTPUT
Reply with ONE JSON object and nothing else — no preamble, no code fence:

{{"case": [{{"lead": "...", "text": "..."}}, ... {n} items],
 "briefing": [{{"lead": "...", "text": "..."}}, ... {n} items]}}

- Exactly {n} points in "case" and exactly {n} in "briefing".
- "lead" is one short sentence making a claim (about ten words; it is set as a \
bold line). "text" is one to three plain sentences backing it up.
- Plain text only: no markdown, no asterisks, no HTML, no line breaks, no \
footnotes or citations.
- LOOK-UPS. In "text" only, wrap a name or term in double square brackets when \
a curious reader may want to look it up: a person, an event, a movement, a \
place, an organisation, another film or book — for example \
[[Giuseppe Garibaldi]]. Each one becomes a link to a Wikipedia search for the \
words inside the brackets, and those words are also what the reader sees: so \
give the name in full as it reads naturally in the sentence ("Giuseppe \
Garibaldi", not "Garibaldi"), keep the brackets tight around the name alone, \
and never add a Wikipedia-style label such as "(film)" or "(1995 film)". Mark \
a name only the FIRST time it appears anywhere in your reply, at most three in \
any one "text", and never mark this film itself. Do not put brackets in a \
"lead".
- If you do not know this film well enough to write all of this accurately, do \
not guess. Reply instead with: {{"error": "<one sentence saying why>"}}
"""


# Appended for the second try at a film the model declined. It adds a way to
# find things out, and nothing more about the film itself.
_RESEARCH = """
RESEARCH
This film is not one to write from memory. You have web search for this call: \
look the film up — who made it, what happens in it, how it was made and how it \
was received — and write the guide from what reliable sources say about it. \
Never use themoviedb.org as a source. Write nothing your sources do not \
support, and make sure they are about THIS film and not another of the same \
name. If the search still turns up too little to write all of this accurately, \
reply with the same {"error": "..."} object.
"""


def build_prompt(body, film, *, research=False):
    """The full prompt for ``film``: the editable body, then the film, then the
    output contract — and, for the second try at a film the model declined
    (``research``), the note saying it may look the film up."""
    year = film.release_date.year if film.release_date else ""
    names = list(
        film.memberships.select_related("collection")
        .order_by("collection__name")
        .values_list("collection__name", flat=True)
    )
    lines = ["", "FILM", f"Title: {film.title}"]
    if year:
        lines.append(f"Year: {year}")
    if names:
        lines.append("In the CineBrats canon as part of: " + "; ".join(names))
    text = body.rstrip() + "\n" + "\n".join(lines) + "\n" + _CONTRACT.format(n=POINTS)
    return text + _RESEARCH if research else text


# -------------------------------------------------------------------- reply ---

_FENCE_OPEN = re.compile(r"^\s*```[a-zA-Z]*\s*")
_FENCE_CLOSE = re.compile(r"\s*```\s*$")
_WS = re.compile(r"\s+")


def _json_object(text):
    raw = _FENCE_CLOSE.sub("", _FENCE_OPEN.sub("", text or ""))
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        raise GuideError("The model's reply held no JSON object.")
    try:
        obj = json.loads(raw[start : end + 1], strict=False)
    except ValueError as exc:
        raise GuideError(f"The model's reply was not valid JSON ({exc}).") from exc
    if not isinstance(obj, dict):
        raise GuideError("The model's reply was not a JSON object.")
    return obj


_TAG = re.compile(r"</?[a-zA-Z][^<>]*>")
# *word* or _word_ used as emphasis — not the asterisks in M*A*S*H or an
# underscore inside a word.
_EMPHASIS = re.compile(r"(?<![\w*])([*_])(?=\S)([^*_\n]+?)(?<=\S)\1(?![\w*])")


_MARKED = re.compile(r"\[\[([^\[\]]*)\]\]")


def _unmark(value):
    """``value`` with any ``[[look-up]]`` brackets removed and the words kept."""
    return _MARKED.sub(r"\1", value).replace("[[", "").replace("]]", "")


def _clean(value):
    """One line of plain text: markup the model was told not to use is taken
    out (it would otherwise show on the page as stray characters), whitespace
    folded."""
    text = _TAG.sub("", value).replace("**", "").replace("__", "")
    text = _EMPHASIS.sub(r"\2", text)
    return _WS.sub(" ", text).strip()


def parse_reply(text):
    """Validate the model's reply into ``{"case": [...], "briefing": [...]}``,
    each a list of exactly ``POINTS`` ``{"lead", "text"}`` dicts. Anything else —
    a refusal, a short list, a point that is not a short claim plus its support —
    raises ``GuideError``; a guide is stored whole or not at all."""
    obj = _json_object(text)
    if obj.get("error"):
        raise GuideDeclinedError(_trim(str(obj["error"])))
    out = {}
    for section in SECTIONS:
        items = obj.get(section)
        if not isinstance(items, list) or len(items) != POINTS:
            got = len(items) if isinstance(items, list) else "no"
            raise GuideError(f"Expected {POINTS} points in '{section}', got {got}.")
        points = []
        for item in items:
            if not isinstance(item, dict):
                raise GuideError(f"A point in '{section}' was not an object.")
            raw_lead, raw_body = item.get("lead"), item.get("text")
            if not isinstance(raw_lead, str) or not isinstance(raw_body, str):
                raise GuideError(f"A point in '{section}' was not plain text.")
            # A claim carries no look-ups; its supporting text may.
            lead, body = _clean(_unmark(raw_lead)), _clean(raw_body)
            if not lead or not body:
                raise GuideError(f"A point in '{section}' was missing text.")
            # Measured as it will read: look-up brackets are not prose.
            if len(lead) > _LEAD_MAX or len(_unmark(body)) > _TEXT_MAX:
                raise GuideError(f"A point in '{section}' ran far too long.")
            points.append({"lead": lead, "text": body})
        out[section] = points
    return out


# ------------------------------------------------------------------ writing ---


def write_guide(film, orch, *, prompt, llm, force=False):
    """Write and store ``film``'s guide, logging the call on ``orch``.

    Returns ``(guide, written)`` — ``written`` is False when the film already
    had a guide and ``force`` was not set (nothing is sent, nothing changes).
    Raises ``GuideError`` when the model could not be reached or its reply was
    not a usable guide; nothing is stored in that case.

    A film the model declines is tried once more with web search. Declined
    again, it raises ``GuideDeclinedError`` and the decline is remembered, so the
    batch callers leave the film alone for ``DECLINE_DAYS``. Calling this
    directly always tries the film, whatever is remembered.
    """
    from catalog.models import WatchGuide, WatchGuideDecline

    existing = WatchGuide.objects.filter(film=film).first()
    if existing is not None and not force:
        return existing, False

    def ask(research):
        try:
            reply, _meta = call_and_log(
                orch,
                llm,
                build_prompt(prompt.body, film, research=research),
                max_tokens=_MAX_TOKENS,
                timeout=_TIMEOUT,
                web_tools=research,
            )
        except Exception as exc:
            raise GuideCallError(
                f"The model call failed: {type(exc).__name__}: {_trim(str(exc))}"
            ) from exc
        return parse_reply(reply)

    written_by = llm_label(llm)
    try:
        content = ask(research=False)
    except GuideDeclinedError:
        try:
            content = ask(research=True)
        except GuideDeclinedError as exc:
            WatchGuideDecline.objects.update_or_create(
                film=film,
                defaults={"reason": exc.reason, "declined_at": timezone.now()},
            )
            raise
        written_by += ", with web search"

    fields = {**content, "written_by": written_by}
    if force:
        guide, _created = WatchGuide.objects.update_or_create(
            film=film, defaults=fields
        )
        created = True
    else:
        # Insert only. The call above can take minutes; if another run (or an
        # editor) gave the film a guide meanwhile, theirs stands and this one
        # is dropped rather than written over it.
        try:
            guide, created = WatchGuide.objects.get_or_create(
                film=film, defaults=fields
            )
        except IntegrityError:
            guide, created = WatchGuide.objects.get(film=film), False
    # The film has a guide now, so there is no decline left to remember.
    WatchGuideDecline.objects.filter(film=film).delete()
    return guide, created


def films_without_guides(queryset):
    """The films in ``queryset`` that have no guide yet."""
    return queryset.filter(watch_guide__isnull=True)


def _decline_cutoff():
    return timezone.now() - datetime.timedelta(days=DECLINE_DAYS)


def films_set_aside(queryset):
    """The films in ``queryset`` with no guide that the model declined recently
    enough to be left alone."""
    return films_without_guides(queryset).filter(
        watch_guide_decline__declined_at__gte=_decline_cutoff()
    )


def films_to_write(queryset):
    """The films in ``queryset`` a batch should attempt: no guide, and not one
    the model declined within the last ``DECLINE_DAYS``."""
    return films_without_guides(queryset).exclude(
        watch_guide_decline__declined_at__gte=_decline_cutoff()
    )


def canon_films():
    """Every film currently in the canon — the films that have a Watch Guide
    page at all."""
    from catalog.models import Film

    return Film.objects.filter(
        orphaned_via_campaign=False, memberships__isnull=False
    ).distinct()


def _write_one(film_pk, orch_pk, prompt_pk, llm_pk, force, stop, own_connection):
    """One film, never raising. On a pool thread (``own_connection``) it opens
    and closes that thread's own database connection; run inline it uses the
    caller's and leaves it alone."""
    from catalog.models import Film

    from .models import LLM, Orchestration, Prompt

    if own_connection:
        close_old_connections()
    title = f"film {film_pk}"
    try:
        if stop.is_set():
            return {"pk": film_pk, "title": title, "outcome": "stopped"}
        film = Film.objects.get(pk=film_pk)
        title = film.title
        _guide, written = write_guide(
            film,
            Orchestration.objects.get(pk=orch_pk),
            prompt=Prompt.objects.get(pk=prompt_pk),
            llm=LLM.objects.get(pk=llm_pk),
            force=force,
        )
        return {
            "pk": film_pk,
            "title": title,
            "outcome": "written" if written else "skipped",
        }
    except GuideError as exc:
        return {
            "pk": film_pk,
            "title": title,
            "outcome": "failed",
            "error": str(exc),
            "call_failed": isinstance(exc, GuideCallError),
            # Declined even after a web search: now set aside, not retried.
            "declined": isinstance(exc, GuideDeclinedError),
        }
    except Exception as exc:  # a worker must never take the batch down
        logger.exception("Watch guide worker failed for film %s", film_pk)
        return {
            "pk": film_pk,
            "title": title,
            "outcome": "failed",
            "error": f"{type(exc).__name__}: {_trim(str(exc))}",
        }
    finally:
        if own_connection:
            connection.close()


def write_many(
    film_pks,
    orch,
    *,
    workers=None,
    force=False,
    on_done=None,
    should_stop=None,
):
    """Write guides for ``film_pks``, a few at a time.

    Returns ``{"written": [...], "skipped": [...], "failed": [...],
    "stopped": [...], "gave_up": bool}`` — the lists hold the workers' result
    dicts; ``gave_up`` is True when the batch stopped itself because the model
    could not be reached for several films running. Raises
    ``GuideError`` only when guide writing is not configured at all; a film that
    fails is reported in ``failed`` and the rest carry on.

    ``workers`` defaults to ``DEFAULT_WORKERS``; with 1, films are written in
    turn on the calling thread.

    ``on_done(done, total, result)`` is called on the CALLING thread as each
    film finishes. ``should_stop()`` is polled between films; once it says so,
    films not yet started are returned as ``stopped`` (a call already in flight
    is allowed to finish — it cannot be interrupted).
    """
    prompt, llm = configuration()
    film_pks = list(film_pks)
    out = {"written": [], "skipped": [], "failed": [], "stopped": [], "gave_up": False}
    if not film_pks:
        return out

    workers = max(1, int(DEFAULT_WORKERS if workers is None else workers))
    stop = threading.Event()
    args = (orch.pk, prompt.pk, llm.pk, force, stop)
    streak = 0  # films in a row that could not reach the model

    def took(done, result):
        nonlocal streak
        out[result["outcome"]].append(result)
        if result["outcome"] == "failed" and result.get("call_failed"):
            streak += 1
            if streak >= _MAX_CALL_FAILURES_IN_A_ROW and not stop.is_set():
                logger.warning("Watch guide batch stopped: the model is unreachable.")
                out["gave_up"] = True
                stop.set()
        elif result["outcome"] != "stopped":
            streak = 0
        # A progress or stop callback that breaks must not lose the results
        # already in hand, nor let the batch run on unsupervised.
        if on_done is not None:
            try:
                on_done(done, len(film_pks), result)
            except Exception:
                logger.exception("Watch guide progress callback failed")
        if should_stop is not None and not stop.is_set():
            try:
                if should_stop():
                    stop.set()
            except Exception:
                logger.exception("Watch guide stop check failed; stopping")
                stop.set()

    if workers == 1:
        # One at a time, on the caller's own thread and connection.
        for done, pk in enumerate(film_pks, start=1):
            took(done, _write_one(pk, *args, own_connection=False))
        return out

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(_write_one, pk, *args, own_connection=True) for pk in film_pks
        ]
        try:
            for done, future in enumerate(as_completed(futures), start=1):
                took(done, future.result())
        except BaseException:
            # Leaving early (an interrupt, a termination signal): nothing that
            # has not started may reach the model. Calls already in flight
            # cannot be recalled and are left to finish.
            stop.set()
            for future in futures:
                future.cancel()
            raise
    return out
