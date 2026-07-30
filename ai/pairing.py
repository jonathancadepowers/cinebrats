"""Guest → Collection pairing: read a visitor's film ratings + three onboarding
answers and ask an LLM to pick the Collections (Movements / Auteurs / Lists) from
the canon that best fit their taste — the new front-door value prop.

This is a LIGHTWEIGHT, synchronous LLM task (one call over the ~75 collections'
names + descriptions), NOT the heavy multi-curator collection *builder*. It reuses
the ``ai`` LLM/prompt infra: the editable ``guest_pairing`` Prompt (loaded by name)
and its ``primary_llm``. The dynamic context (rated films, answers, the collection
catalog, the output contract) is appended by code so editing the prompt body only
changes voice/instructions.

Callers get a list of ``{"name", "slug", "lens", "reason"}`` picks or a
``PairingError`` (misconfig, no key, provider error, or unparseable output) — the
view degrades gracefully, never 500s.
"""

import json
import re

from ai.integrations import call_and_log  # patched in tests

# How long/large the single pairing call may run. Small — one JSON reply.
_MAX_TOKENS = 1200
_TIMEOUT = 60


class PairingError(Exception):
    """Any reason pairing couldn't produce picks (config, key, provider, parse)."""


def _catalog_lines(collections):
    lines = []
    for c in collections:
        blurb = c.short_description or ""
        if not blurb and c.description:
            blurb = c.description.strip().splitlines()[0]
        lines.append(f"- {c.name} [{c.lens.name}] — {blurb.strip()[:240]}")
    return "\n".join(lines)


def _rated_lines(ratings, films_by_id):
    out = []
    for k, r in ratings.items():
        fid = int(k) if str(k).isdigit() else None
        f = films_by_id.get(fid)
        if not f:
            continue
        year = f.release_date.year if f.release_date else "—"
        try:
            out.append(f"- {f.title} ({year}) — rated {float(r):.2f}")
        except (TypeError, ValueError):
            continue
    return "\n".join(out)


def _build_context(rated_text, answers, catalog_text, limit):
    return (
        "\n\n--- THE VIEWER'S RATED FILMS (personal rating, 0.00 = disliked … "
        "1.00 = adored) ---\n" + rated_text + "\n\n--- THE VIEWER'S ANSWERS ---\n"
        f"Enjoys foreign-language films: {answers.get('foreign', '—')}\n"
        f"Favorite genres: {answers.get('genres', '—')}\n"
        f"Oldest decade they'll watch: {answers.get('oldest_decade', '—')}\n"
        "\n--- THE COLLECTIONS YOU MAY CHOOSE FROM (pick ONLY from this list, "
        "by exact name) ---\n" + catalog_text + "\n\n--- OUTPUT ---\n"
        'Return ONLY minified JSON, no prose: {"picks":[{"collection":"<exact '
        'name from the list above>","reason":"<one warm sentence, under 160 '
        "characters, naming why it fits THEIR taste and citing a film or two "
        'they rated highly>"}]}. '
        f"Choose exactly {limit} collections, the best fits, most-confident first."
    )


def _parse_picks(text, collections, limit):
    """Pull the JSON object out of the reply and resolve each pick to a real
    Collection (exact, then case-insensitive). Unknown names are skipped."""
    if not text:
        return []
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return []
    by_exact = {c.name: c for c in collections}
    by_lower = {c.name.lower(): c for c in collections}
    picks = []
    seen = set()
    for item in data.get("picks", []) or []:
        name = (item.get("collection") or "").strip()
        col = by_exact.get(name) or by_lower.get(name.lower())
        if not col or col.id in seen:
            continue
        seen.add(col.id)
        reason = (item.get("reason") or "").strip()[:200]
        picks.append(
            {
                "name": col.name,
                "slug": col.slug,
                "lens": col.lens.name,
                "reason": reason,
            }
        )
        if len(picks) >= limit:
            break
    return picks


def pair_collections(ratings, answers, *, limit=2):
    """Pick ``limit`` Collections that fit ``ratings`` (``{film_id: rating}``) +
    ``answers`` (foreign / genres / oldest_decade). Returns a list of pick dicts;
    raises ``PairingError`` on any failure."""
    from catalog.models import Collection, Film

    from .models import Orchestration, Prompt

    if not isinstance(ratings, dict) or not ratings:
        raise PairingError("No ratings provided.")

    prompt = (
        Prompt.objects.filter(name="guest_pairing")
        .select_related("primary_llm")
        .first()
    )
    if not prompt:
        raise PairingError("The 'guest_pairing' prompt is not configured.")
    llm = prompt.primary_llm
    if not llm:
        raise PairingError("The 'guest_pairing' prompt has no LLM attached.")
    if not llm.api_key:
        raise PairingError("No API key is configured for the pairing LLM.")

    collections = list(Collection.objects.select_related("lens").order_by("name"))
    if not collections:
        raise PairingError("There are no Collections to pair with.")

    fids = [int(k) for k in ratings if str(k).isdigit()]
    films_by_id = {f.id: f for f in Film.objects.filter(id__in=fids)}
    rated_text = _rated_lines(ratings, films_by_id)
    if not rated_text:
        raise PairingError("None of the provided ratings match real films.")

    prompt_text = prompt.body + _build_context(
        rated_text, answers or {}, _catalog_lines(collections), limit
    )

    orch = Orchestration.objects.create(
        kind=Orchestration.Kind.GUEST_PAIRING,
        status=Orchestration.Status.PENDING,
        description="Guest collection pairing",
    )
    try:
        text, _meta = call_and_log(
            orch, llm, prompt_text, max_tokens=_MAX_TOKENS, timeout=_TIMEOUT
        )
    except Exception as exc:  # provider/network error already logged by call_and_log
        orch.status = Orchestration.Status.FAILED
        orch.error = f"{type(exc).__name__}: {exc}"[:2000]
        orch.save(update_fields=["status", "error"])
        raise PairingError("The pairing model call failed.") from exc

    picks = _parse_picks(text, collections, limit)
    orch.status = (
        Orchestration.Status.COMPLETED if picks else Orchestration.Status.FAILED
    )
    orch.save(update_fields=["status"])
    if not picks:
        raise PairingError("The model returned no usable recommendations.")
    return picks
