"""Taste → Collection pairing: read a viewer's film ratings + three onboarding
answers and ask an LLM to pick the Collections (Movements / Auteurs / Lists) from
the canon that best fit their taste — the new front-door value prop. Used for
guests and signed-in members alike.

This is a LIGHTWEIGHT, synchronous LLM task (one call over the ~75 collections'
names + descriptions), NOT the heavy multi-curator collection *builder*. It reuses
the ``ai`` LLM/prompt infra: the editable ``collection_pairing`` Prompt (loaded by name)
and its ``primary_llm``. The dynamic context (rated films, answers, the collection
catalog, the output contract) is appended by code so editing the prompt body only
changes voice/instructions.

Callers get a list of ``{"name", "slug", "lens", "reason"}`` picks or a
``PairingError`` (misconfig, no key, provider error, or unparseable output) — the
view degrades gracefully, never 500s.
"""

import json
import re

from django.utils.html import escape

from ai.integrations import call_and_log  # patched in tests

# How long/large the single pairing call may run. Small — one JSON reply.
_MAX_TOKENS = 1200
_TIMEOUT = 60

# Never recommend these Collections (the broad "greatest ever" Lists). They're the
# canon's spine + its two companion best-of-all-time Lists — too generic to be a
# taste-matched pairing or a fresh goal, so they're filtered from both the /logger
# pairing pool and the /canon goal recommender. Keyed by slug (stable, never
# regenerated). Add a slug here to exclude a Collection from all AI recommendations.
_EXCLUDED_REC_SLUGS = frozenset(
    {
        "the-greatest-films-of-all-time",  # Greatest 250 Films of All Time (the spine)
        "beyond-250-the-rest-of-the-greatest-films-of-all-t",  # Beyond 250
        "greatest-films-of-the-21st-century-so-far",  # Greatest Films of the 21st Century (So Far)
    }
)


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
    focus = answers.get("focus") or ""
    if isinstance(focus, (list, tuple)):
        focus = ", ".join(str(f) for f in focus if f)
    return (
        "\n\n--- THE VIEWER'S RATED FILMS (personal rating, 0.00 = disliked … "
        "1.00 = adored) ---\n" + rated_text + "\n\n--- THE VIEWER'S ANSWERS ---\n"
        f"Enjoys non-English films: {answers.get('foreign', '—')}\n"
        f"Collection types they want: {focus or '—'}\n"
        f"Oldest decade they'll watch: {answers.get('oldest_decade', '—')}\n"
        "\n--- THE COLLECTIONS YOU MAY CHOOSE FROM (pick ONLY from this list, "
        "by exact name) ---\n" + catalog_text + "\n\n--- OUTPUT ---\n"
        'Return ONLY minified JSON, no prose: {"picks":[{"collection":"<exact '
        'name from the list above>","reason":"<one warm sentence, under 160 '
        "characters, naming why it fits THEIR taste and citing a film or two "
        "they rated highly — wrap EVERY film title you name in double asterisks, "
        'e.g. **Zodiac**>"}]}. '
        f"You MUST return exactly {limit} DISTINCT collections — no more, no fewer — "
        "ordered best-fit first. If fewer than that are perfect matches, include the "
        "next-strongest fits so you always reach the count."
    )


def _format_reason(raw):
    """Escape the reason, then render ``**film title**`` markers as ``<b>…</b>``.
    The inner text is escaped before the tag is added, so the result is safe HTML
    the client can drop in via innerHTML."""
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escape((raw or "").strip()))


def _norm(s):
    """Normalize a collection name for forgiving matching: drop a trailing
    ``[Lens]`` / ``(Lens)`` annotation (the catalog is shown as ``Name [Lens]``,
    which the model sometimes echoes back), collapse whitespace, lowercase."""
    s = re.sub(r"\s*[\[(][^\])]*[\])]\s*$", "", s or "")
    return re.sub(r"\s+", " ", s).strip().lower()


def _parse_picks(text, collections, limit):
    """Pull the picks out of the reply and resolve each to a real Collection.

    Tolerant of how the model actually formats things: accepts the documented
    ``{"picks":[...]}`` object OR a bare ``[...]`` array; the collection under a
    ``collection`` / ``name`` / ``title`` key; and matches exact → case-insensitive
    → normalized (so ``"Elevated Horror [Movements]"`` still resolves). Unknown
    names are skipped."""
    if not text:
        return []
    data = None
    # prefer the {...} object form, but fall back to a bare [...] array
    for pat in (r"\{.*\}", r"\[.*\]"):
        m = re.search(pat, text, re.DOTALL)
        if not m:
            continue
        try:
            data = json.loads(m.group(0))
            break
        except (ValueError, TypeError):
            data = None
    if data is None:
        return []
    items = data.get("picks") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    by_exact = {c.name: c for c in collections}
    by_lower = {c.name.lower(): c for c in collections}
    by_norm = {_norm(c.name): c for c in collections}
    picks = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        name = (
            item.get("collection") or item.get("name") or item.get("title") or ""
        ).strip()
        if not name:
            continue
        col = (
            by_exact.get(name) or by_lower.get(name.lower()) or by_norm.get(_norm(name))
        )
        if not col or col.id in seen:
            continue
        seen.add(col.id)
        reason = (item.get("reason") or item.get("why") or "").strip()[:220]
        picks.append(
            {
                "id": col.id,
                "name": col.name,
                "slug": col.slug,
                "lens": col.lens.name,
                "reason": _format_reason(reason),
            }
        )
        if len(picks) >= limit:
            break
    return picks


def pair_collections(ratings, answers, *, limit=3, collections=None):
    """Pick ``limit`` Collections that fit ``ratings`` (``{film_id: rating}``) +
    ``answers`` (foreign / focus / oldest_decade). ``collections`` restricts the
    candidate pool (default: the whole canon) — callers pass a pre-filtered pool to,
    e.g., exclude Collections the viewer has already mostly seen. Returns a list of
    pick dicts; raises ``PairingError`` on any failure."""
    from catalog.models import Collection, Film

    from .models import Orchestration, Prompt

    if not isinstance(ratings, dict) or not ratings:
        raise PairingError("No ratings provided.")

    prompt = (
        Prompt.objects.filter(name="collection_pairing")
        .select_related("primary_llm")
        .first()
    )
    if not prompt:
        raise PairingError("The 'collection_pairing' prompt is not configured.")
    llm = prompt.primary_llm
    if not llm:
        raise PairingError("The 'collection_pairing' prompt has no LLM attached.")
    if not llm.api_key:
        raise PairingError("No API key is configured for the pairing LLM.")

    if collections is None:
        collections = list(Collection.objects.select_related("lens").order_by("name"))
    else:
        collections = list(collections)
    # Never surface the broad best-of-all-time Lists as pairings, whatever pool the
    # caller passed (see _EXCLUDED_REC_SLUGS).
    collections = [c for c in collections if c.slug not in _EXCLUDED_REC_SLUGS]
    if not collections:
        raise PairingError("There are no Collections to pair with.")

    fids = [int(k) for k in ratings if str(k).isdigit()]
    films_by_id = {f.id: f for f in Film.objects.filter(id__in=fids)}
    rated_text = _rated_lines(ratings, films_by_id)
    if not rated_text:
        raise PairingError("None of the provided ratings match real films.")

    # over-request: the model occasionally returns fewer than asked, so request a
    # couple extra and slice back to `limit` — keeps three reliable without a retry
    ask = limit + 2
    prompt_text = prompt.body + _build_context(
        rated_text, answers or {}, _catalog_lines(collections), ask
    )

    orch = Orchestration.objects.create(
        kind=Orchestration.Kind.COLLECTION_PAIRING,
        status=Orchestration.Status.PENDING,
        description="Taste → Collection pairing",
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

    picks = _parse_picks(text, collections, ask)
    orch.status = (
        Orchestration.Status.COMPLETED if picks else Orchestration.Status.FAILED
    )
    orch.save(update_fields=["status"])
    if not picks:
        raise PairingError("The model returned no usable recommendations.")

    from scoring.scoring import catalog_index, fmt_points, points_to_finish

    idx = catalog_index()
    seen = {int(k) for k in ratings if str(k).isdigit()}

    # guarantee exactly `limit` picks: if the model still came up short, pad with the
    # highest-value collections it didn't pick (a warm generic reason)
    if len(picks) < limit:
        chosen = {p["id"] for p in picks}
        extras = sorted(
            (c for c in collections if c.id not in chosen),
            key=lambda c: points_to_finish(idx, c.id, seen),
            reverse=True,
        )
        for c in extras:
            if len(picks) >= limit:
                break
            picks.append(
                {
                    "id": c.id,
                    "name": c.name,
                    "slug": c.slug,
                    "lens": c.lens.name,
                    "reason": _format_reason(
                        "A strong fit for your taste — dive in and explore it."
                    ),
                }
            )

    picks = picks[:limit]
    # enrich each pick with its film count + the points the viewer would gain by
    # finishing it (their rated films count as "seen", so it's points-to-finish).
    # ``id`` stays on the pick so the client can turn a pick into a Goal on sign-up.
    # ``film_titles`` = first 5 (chronological) for the "N films" hover tooltip.
    from catalog.models import CollectionFilm

    for p in picks:
        cid = p.get("id")
        films = idx["coll_films"].get(cid, set())
        p["films"] = len(films)
        p["points"] = fmt_points(points_to_finish(idx, cid, seen) if cid else 0.0)
        p["film_titles"] = list(
            CollectionFilm.objects.filter(collection_id=cid)
            .order_by("film__release_date", "film__title")
            .values_list("film__title", flat=True)[:5]
        )
    return picks


# Default: exclude a Collection from goal recommendations once the member has seen
# this fraction of its films (overridden by the ``ai_goal_rec_seen_cap`` Setting).
# Recommending a mostly-consumed Collection as a fresh goal is pointless, and the
# hard filter is more reliable than asking the LLM to avoid them.
_SEEN_FRACTION_CAP_DEFAULT = 0.6


def _seen_fraction_cap():
    from ops.models import Setting

    try:
        cap = float(Setting.get("ai_goal_rec_seen_cap", "0.6") or 0.6)
    except (TypeError, ValueError):
        cap = _SEEN_FRACTION_CAP_DEFAULT
    return min(max(cap, 0.0), 1.0)


def recommend_goal_for_user(user):
    """Recommend ONE new Collection goal for a signed-in member, from their own
    logged ratings + saved taste answers. Filters the candidate pool to Collections
    they haven't mostly seen and don't already have as a goal, so the LLM can only
    ever suggest a genuinely fresh goal. Returns a pick dict or raises
    ``PairingError``."""
    from accounts.models import Goal, UserFilm
    from catalog.models import Collection
    from scoring.scoring import catalog_index

    ratings = {
        str(fid): float(r)
        for fid, r in UserFilm.objects.filter(user=user).values_list(
            "film_id", "rating"
        )
    }
    if not ratings:
        raise PairingError("Rate some films first so we can learn your taste.")
    answers = {
        "foreign": user.taste_foreign,
        "oldest_decade": user.taste_oldest_decade,
        "focus": user.taste_collection_types or [],
    }

    idx = catalog_index()
    seen = {int(k) for k in ratings if str(k).isdigit()}
    goal_ids = set(
        Goal.objects.filter(user=user).values_list("collection_id", flat=True)
    )
    cap = _seen_fraction_cap()
    candidates = []
    for c in Collection.objects.select_related("lens"):
        if c.slug in _EXCLUDED_REC_SLUGS:
            continue  # never recommend the broad best-of-all-time Lists
        if c.id in goal_ids:
            continue
        films = idx["coll_films"].get(c.id, set())
        if not films:
            continue
        if len(films & seen) / len(films) >= cap:
            continue  # already mostly consumed → not a fresh goal
        candidates.append(c)
    if not candidates:
        raise PairingError("No fresh Collections left to recommend.")

    picks = pair_collections(ratings, answers, limit=1, collections=candidates)
    return picks[0] if picks else None
