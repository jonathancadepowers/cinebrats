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

# How long/large the single pairing call may run. One JSON reply — now also
# carrying a taste headline + summary and up to ~8 picks, so a touch more room.
_MAX_TOKENS = 1600
_TIMEOUT = 60

# Shown when the model omits the bespoke taste read (rare). Editorial, generic.
_DEFAULT_HEADLINE = "You like films with a point of view."
_DEFAULT_SUMMARY = (
    "Based on what you've rated, here are the corners of the canon that fit you best."
)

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


# The questionnaire's "Collection types" answers → the Lens slug each maps to, so a
# stated preference can restrict the candidate pool (the pool is heavily Auteur-tilted).
_FOCUS_LENS = {
    "all-time greatest lists": "lists",
    "important film movements": "movements",
    "works of essential directors": "auteurs",
    # tolerate the bare lens names too, in case a caller passes those
    "lists": "lists",
    "movements": "movements",
    "auteurs": "auteurs",
}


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
        "Return ONLY minified JSON, no prose, with this exact shape: "
        '{"headline":"...","summary":"...","picks":[{"collection":"<exact name '
        'from the list above>","reason":"...","match":<int>}]}.\n'
        '"headline": one sentence of the form "You like ___ films." where the blank '
        "is a 2-4 word taste descriptor. Wrap that descriptor (and ONLY that "
        "descriptor) in single asterisks so it can be visually emphasised, e.g. "
        '"You like *patient, painterly* films." or "You like *brash, formally '
        'daring* films." Editorial register — confident and precise, like a New '
        "Yorker critic. No jokes, no puns, no cutesiness.\n"
        '"summary": one or two sentences (<=240 characters), same editorial register, '
        'written in the SECOND PERSON — address the reader directly as "you" '
        '(e.g. "You gravitate toward…", "leaves you cold"), never "they", "them", or '
        '"this viewer". Describe what you are drawn to AND what tends to leave you '
        "cold, grounded in the films you rated. Wrap EVERY film title you name in "
        "double asterisks (e.g. **Caché**). State it plainly; do not hedge.\n"
        '"picks": each has "reason" (one warm sentence under 160 characters, written '
        'in the SECOND PERSON — address the reader as "you", never "they"/"them" — '
        "naming why it fits your taste and citing a film or two you rated highly; wrap "
        'EVERY film title in double asterisks, e.g. **Zodiac**) and "match" (an '
        "integer 70-99 for how strongly it fits your taste; the FIRST pick highest, "
        "strictly descending, never below 70).\n"
        f"You MUST return exactly {limit} DISTINCT collections — no more, no fewer — "
        "ordered best-fit first. If fewer than that are perfect matches, include the "
        "next-strongest fits so you always reach the count.\n"
        "VIEWER PREFERENCES — weigh ALL THREE answers above (foreign-language, oldest "
        "decade, Collection types), using what you know about each Collection's films:\n"
        "• Foreign-language: if they prefer English, favor mostly-English Collections "
        "and avoid heavily-subtitled ones unless the taste fit is overwhelming; if they "
        "love non-English film, foreign-language Collections are very welcome.\n"
        "• Oldest decade: prefer Collections whose films largely fall at or after that "
        "decade; avoid ones centered on older films unless the fit is overwhelming.\n"
        "• Collection types: map each choice to the Lens tag in brackets — 'All-time "
        "greatest Lists' → [Lists], 'Important film Movements' → [Movements], 'Works of "
        "Essential Directors' → [Auteurs]; strongly prefer the requested Lens type(s), "
        "filling the count with those first and only falling back to another type when "
        "there genuinely aren't enough decent matches to reach the count.\n"
        "These are strong preferences, not hard filters — the rated films still drive "
        "the taste match, but respect all three whenever you can."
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
                "match": _match_value(item.get("match"), len(picks)),
            }
        )
        if len(picks) >= limit:
            break
    return picks


def _match_value(raw, rank):
    """A flattering taste-match percentage. Honors the model's number when it's a
    sane int (clamped 70-99); otherwise falls back to a descending default by rank
    (96, 91, 86, …, floor 70) so the figure always reads as a strong, ranked fit.
    It's a marketing signal, not a measurement."""
    try:
        return min(99, max(70, round(float(raw))))
    except (TypeError, ValueError):
        return max(70, 96 - rank * 5)


def _extract_taste(text):
    """Pull the bespoke taste ``headline`` + ``summary`` from the reply. Best-effort
    (same tolerant JSON scan as the picks); returns ``(None, None)`` when absent."""
    if not text:
        return None, None
    for pat in (r"\{.*\}", r"\[.*\]"):
        m = re.search(pat, text, re.DOTALL)
        if not m:
            continue
        try:
            data = json.loads(m.group(0))
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict):
            return (data.get("headline") or "").strip() or None, (
                data.get("summary") or ""
            ).strip() or None
        return None, None
    return None, None


def _run(ratings, answers, *, limit=3, collections=None, seen_film_ids=None):
    """Core pairing: pick ``limit`` Collections that fit ``ratings``
    (``{film_id: rating}``) + ``answers`` (foreign / focus / oldest_decade).
    ``collections`` restricts the candidate pool (default: the whole canon).
    ``seen_film_ids`` is an optional broader "films the viewer has already
    seen" set (e.g. a full imported watch history, beyond just the films
    being rated here) — folded into the same seen-set used for the Auteur
    dedupe and the mostly-seen prune below, so a big Letterboxd import is
    actually taken into account even though only a handful of films are
    being rated in this call.
    Returns ``(picks, raw_reply_text)``; raises ``PairingError`` on any failure.
    Wrapped by ``pair_collections`` (list) and ``pair_collections_rich`` (dict with
    the taste headline/summary)."""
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

    # Never recommend an Auteur collection the viewer has already dipped into: if
    # they rated ANY film that belongs to it, they know that director's work, so
    # "Essential <Director>" is a stale, mostly-complete pairing. Membership-based
    # (not name-matching), so it's robust to directing duos and name-format variance
    # — e.g. the collection "Joel and Ethan Coen" vs a film's "Joel Coen, Ethan Coen".
    # Guard against pruning the pool to nothing.
    from scoring.scoring import catalog_index

    idx = catalog_index()
    seen_ids = {int(k) for k in ratings if str(k).isdigit()}
    if seen_film_ids:
        seen_ids |= {int(x) for x in seen_film_ids}
    pruned = [
        c
        for c in collections
        if not (
            getattr(c.lens, "slug", "") == "auteurs"
            and (idx["coll_films"].get(c.id, set()) & seen_ids)
        )
    ]
    if pruned:
        collections = pruned

    # Never recommend a Collection the viewer's basically already finished —
    # same cheap deterministic rule the /canon goal recommender uses, applied
    # here too now that seen_ids may include a full imported watch history.
    collections = _prune_mostly_seen(collections, idx, seen_ids)

    # Honor the viewer's chosen Collection types by RESTRICTING the candidate pool to
    # those Lens types (the pool is ~72% Auteurs, so a prompt hint alone gets drowned
    # out). Only restrict if it leaves enough to work with — otherwise keep the full
    # pool so we never starve the results.
    focus_raw = (answers or {}).get("focus") or []
    if isinstance(focus_raw, str):
        focus_raw = [focus_raw]
    wanted_lenses = {_FOCUS_LENS.get(str(f).strip().lower()) for f in focus_raw}
    wanted_lenses.discard(None)
    if wanted_lenses:
        focused = [
            c for c in collections if getattr(c.lens, "slug", "") in wanted_lenses
        ]
        if len(focused) >= min(limit, 3):
            collections = focused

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

    from scoring.scoring import fmt_points, points_to_finish

    # idx + seen_ids already computed above (the Auteur-membership prune); reuse them.
    seen = seen_ids

    # Fallback: top up to `limit` from the highest-value collections the model didn't
    # pick — so the viewer always gets recommendations even when the model returned
    # too few or NOTHING usable (unparseable/empty output). Runs even at 0 picks.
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
                    "match": _match_value(None, len(picks)),
                    # Not the model's pick: a pad from the most points to
                    # finish, so a caller can say so rather than print filler.
                    "padded": True,
                }
            )

    # Record the outcome now that the fallback has had its chance. Fall-fall-back:
    # if there was genuinely nothing to pad from (no candidate collections at all),
    # surface the "try again" error to the client instead of empty results.
    orch.status = (
        Orchestration.Status.COMPLETED if picks else Orchestration.Status.FAILED
    )
    orch.save(update_fields=["status"])
    if not picks:
        raise PairingError("No collections available to recommend.")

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
    return picks, text


def pair_collections(
    ratings, answers, *, limit=3, collections=None, seen_film_ids=None
):
    """Pick ``limit`` best-fit Collections. Returns a list of pick dicts (each with
    ``id, name, slug, lens, reason, match, films, points, film_titles``); raises
    ``PairingError`` on failure. The stable list API used by the goal recommender
    and tests — the taste headline/summary are available via ``pair_collections_rich``."""
    picks, _text = _run(
        ratings,
        answers,
        limit=limit,
        collections=collections,
        seen_film_ids=seen_film_ids,
    )
    return picks


def pair_collections_rich(
    ratings, answers, *, limit=6, collections=None, seen_film_ids=None
):
    """Like ``pair_collections`` but also returns the bespoke taste read for the
    /logger results modal: ``{"headline", "summary", "picks"}``. Defaults to 6 picks
    so the client can show three and keep the rest as swap candidates (no extra LLM
    call). Falls back to a generic editorial headline/summary if the model omits them."""
    picks, text = _run(
        ratings,
        answers,
        limit=limit,
        collections=collections,
        seen_film_ids=seen_film_ids,
    )
    headline, summary = _extract_taste(text)
    return {
        "headline": headline or _DEFAULT_HEADLINE,
        "summary": summary or _DEFAULT_SUMMARY,
        "picks": picks,
    }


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


def _prune_mostly_seen(collections, idx, seen_ids, *, cap=None, keep_if_empty=True):
    """Drop any Collection whose already-seen fraction (of ``seen_ids``) is at
    or above ``cap`` (default: the ``ai_goal_rec_seen_cap`` Setting).

    This is a cheap, deterministic, Python-side filter — same rule the /canon
    goal recommender already used, now shared — rather than asking the LLM to
    reason about completion state on top of everything else it's weighing.
    ``keep_if_empty`` controls what happens if the filter would remove every
    candidate: True (pairing's default) falls back to the unfiltered pool, so
    a recommendation always comes back; False (the single-goal recommender)
    returns an empty list so the caller can raise instead of suggesting a
    Collection the viewer's basically already finished."""
    if cap is None:
        cap = _seen_fraction_cap()
    kept = []
    for c in collections:
        members = idx["coll_films"].get(c.id) or set()
        if members and len(members & seen_ids) / len(members) >= cap:
            continue
        kept.append(c)
    if not kept and keep_if_empty:
        return list(collections)
    return kept


def recommend_goal_for_user(user, pool=None):
    """Recommend ONE new Collection goal for a signed-in member, from their own
    logged ratings + saved taste answers. Filters the candidate pool to Collections
    they haven't mostly seen and don't already have as a goal, so the LLM can only
    ever suggest a genuinely fresh goal. ``pool`` (a set of Collection ids)
    narrows the candidates further. Returns a pick dict or raises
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
    candidates = [
        c
        for c in Collection.objects.select_related("lens")
        if c.slug not in _EXCLUDED_REC_SLUGS  # never the best-of-all-time Lists
        and c.id not in goal_ids
        and idx["coll_films"].get(c.id)  # a goal needs at least one film
        and (pool is None or c.id in pool)
    ]
    # Already mostly consumed → not a fresh goal. Unlike pairing's fallback,
    # this must NOT fall back to a stale pool — an empty result here means
    # "genuinely nothing fresh left," which is a real error to surface.
    candidates = _prune_mostly_seen(candidates, idx, seen, keep_if_empty=False)
    if not candidates:
        raise PairingError("No fresh Collections left to recommend.")

    picks = pair_collections(ratings, answers, limit=1, collections=candidates)
    return picks[0] if picks else None
