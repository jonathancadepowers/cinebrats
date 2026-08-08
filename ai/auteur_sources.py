"""Admin-triggered discovery of holistic, career-spanning sources about one Auteur
(articles / long interviews / YouTube video essays) for a Substack guide.

A web-searching LLM run (Anthropic server-side web tools via ``call_and_log`` with
``web_tools=True``) that saves everything it finds as ``candidate`` AuteurSource
rows for the editor to keep or discard. Runs async — an ``Orchestration`` + a daemon
thread — because searching across a whole career is slow. Never raises into the
request; failures land on the Orchestration (status FAILED + error), polled by the UI.

The editable voice/instructions live in the seeded ``auteur_sources`` Prompt; the
dynamic context (the auteur, their films, the JSON output contract) is appended here.
"""

import json
import logging
import re
import threading

from django.db import close_old_connections, connection, transaction

from ai.integrations import call_and_log  # patched in tests
from ai.models import AuteurSource, Orchestration, Prompt

log = logging.getLogger(__name__)

# Server-side web search over a whole career is slow — give it room. (This is an
# admin-only, local research task; not on the user request path.)
_MAX_TOKENS = 8000
_TIMEOUT = 600  # seconds
# We want only a handful of the very best sources; curate from search snippets
# rather than fetching every page (the slow part). Fewer sources + search-first =
# a run that finishes in a couple of minutes instead of ~10.
_MAX_SOURCES = 5

_KIND_MAP = {
    "article": AuteurSource.Kind.ARTICLE,
    "interview": AuteurSource.Kind.INTERVIEW,
    "video": AuteurSource.Kind.VIDEO,
}


def start_source_search_async(collection):
    """Create the Orchestration and kick off the search in a background thread.
    Returns the Orchestration immediately (status pending)."""
    orch = Orchestration.objects.create(
        kind=Orchestration.Kind.AUTEUR_SOURCES,
        collection=collection,  # the auteur this run is about (lets the UI poll it)
        description=f"Auteur sources — {collection.name}",
        status=Orchestration.Status.PENDING,
    )
    cid = collection.pk

    def _spawn():
        threading.Thread(target=_run_search, args=(orch.pk, cid), daemon=True).start()

    transaction.on_commit(_spawn)  # row durably visible before the thread reads it
    return orch


def _film_lines(collection):
    mems = collection.memberships.select_related("film").order_by(
        "film__release_date", "film__title"
    )
    out = []
    for m in mems:
        year = m.film.release_date.year if m.film.release_date else "—"
        out.append(f"- {m.film.title} ({year})")
    return "\n".join(out)


def _build_prompt(prompt_body, name, film_text, exclude=None):
    films_block = (
        "\n--- THEIR FILMS IN OUR CANON (context only — do NOT review these "
        "individually) ---\n" + film_text + "\n"
        if film_text
        else ""
    )
    exclude_block = ""
    if exclude:
        lines = "\n".join(f"- {t} — {u}" for t, u in exclude)
        exclude_block = (
            "\n--- ALREADY FOUND (do NOT return any of these again) ---\n"
            "We already have the sources below. Find DIFFERENT, additional sources — "
            "do not repeat any of these URLs or near-duplicates of them:\n"
            + lines
            + "\n"
        )
    return (
        prompt_body
        + f"\n\n--- THE AUTEUR ---\n{name}\n"
        + films_block
        + exclude_block
        + "\n--- SEARCH STRATEGY (important — keep this fast) ---\n"
        "Work primarily from web_search results. A search result's title, snippet, "
        "and URL are usually enough to judge whether a piece is holistic and worth "
        "keeping — so curate straight from the search results. Do NOT fetch every "
        "result; that is slow and unnecessary. Use web_fetch only sparingly, in the "
        "rare case a snippet is genuinely ambiguous and you cannot otherwise tell "
        "whether the source is career-spanning. A few targeted searches, then decide.\n"
        + "\n--- OUTPUT ---\nReturn ONLY minified JSON, no prose, of this exact "
        'shape: {"sources":[{"title":"...","url":"https://...","kind":"article|'
        'interview|video","summary":"one sentence on what it is"}]}. '
        "Every url must be a real, reachable link (do not invent). "
        "EVERY source MUST include a non-empty `summary` — one clear sentence "
        'describing what the piece is (its format and what it covers, e.g. "A '
        'career-spanning Film Comment interview" or "A video essay on his recurring '
        'themes"). Never leave `summary` blank or omit it; a source without a '
        "summary is invalid, so write one for every single source. Return AT MOST "
        f"{_MAX_SOURCES} sources — only the very best, with a spread of formats. "
        "Returning fewer is fine if only a few are genuinely strong."
    )


def _parse_sources(text):
    """Pull the sources array out of the reply (tolerant JSON scan)."""
    if not text:
        return []
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return []
    items = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        url = (it.get("url") or "").strip()
        title = (it.get("title") or "").strip()
        if not url.startswith("http") or not title:
            continue
        out.append(
            {
                "url": url[:600],
                "title": title[:300],
                "kind": _KIND_MAP.get(
                    str(it.get("kind", "")).strip().lower(), AuteurSource.Kind.OTHER
                ),
                "summary": (it.get("summary") or "").strip()[:1000],
            }
        )
    return out[:_MAX_SOURCES]  # never keep more than we asked for


def _save_sources(collection, sources):
    """Insert found sources as AI candidates; idempotent per (collection, url)."""
    created = 0
    for s in sources:
        _obj, was_created = AuteurSource.objects.get_or_create(
            collection=collection,
            url=s["url"],
            defaults={
                "title": s["title"],
                "kind": s["kind"],
                "summary": s["summary"],
                "origin": AuteurSource.Origin.AI,
                "status": AuteurSource.Status.CANDIDATE,
            },
        )
        if was_created:
            created += 1
    return created


def _fail(orch, msg):
    orch.status = Orchestration.Status.FAILED
    orch.error = msg[:2000]
    orch.save(update_fields=["status", "error", "updated_at"])


def _run_search(orch_pk, collection_pk):
    close_old_connections()
    try:
        from catalog.models import Collection

        orch = Orchestration.objects.get(pk=orch_pk)
        collection = Collection.objects.select_related("lens").get(pk=collection_pk)
        prompt = (
            Prompt.objects.filter(name="auteur_sources")
            .select_related("primary_llm")
            .first()
        )
        if not prompt or not prompt.primary_llm or not prompt.primary_llm.api_key:
            _fail(orch, "The 'auteur_sources' prompt or its LLM/API key is not set.")
            return
        orch.status = Orchestration.Status.CURATING
        orch.save(update_fields=["status", "updated_at"])

        # Exclude everything already on this auteur (any status — including
        # discarded, so a rejected source isn't surfaced again) so a re-run finds
        # genuinely additional sources.
        existing = list(collection.auteur_sources.values_list("title", "url"))
        prompt_text = _build_prompt(
            prompt.body, collection.name, _film_lines(collection), existing
        )
        text, _meta = call_and_log(
            orch,
            prompt.primary_llm,
            prompt_text,
            max_tokens=_MAX_TOKENS,
            timeout=_TIMEOUT,
            web_tools=True,
        )
        sources = _parse_sources(text)
        created = _save_sources(collection, sources)
        orch.status = Orchestration.Status.COMPLETED
        orch.result = {"found": len(sources), "created": created}
        orch.save(update_fields=["status", "result", "updated_at"])
    except Exception as exc:  # never leak; land it on the orchestration
        log.exception("auteur source search failed")
        try:
            orch = Orchestration.objects.get(pk=orch_pk)
            _fail(orch, f"{type(exc).__name__}: {exc}")
        except Exception:
            pass
    finally:
        connection.close()
