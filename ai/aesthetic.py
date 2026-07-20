"""Generate a member's "Cinematic Aesthetic" from their Top Ten films.

Reuses the existing LLM plumbing: the editable ``cinematic_aesthetic`` Prompt
(loaded by name), the Anthropic ``LLM`` row, and ``call_and_log`` — so every run
is audited (Orchestration + LLMLog) and visible on the /admin exchanges page.
Synchronous: the caller runs this inside the request that triggered it and shows
a "Generating…" state client-side while it's in flight.
"""

from catalog.tmdb import movie_basics

_PROMPT_NAME = "cinematic_aesthetic"
_MAX_TOKENS = 1200   # room for adaptive thinking; the paragraph itself is ~50 words
_TIMEOUT = 90        # seconds


def _top_ten_block(user):
    """The user's Top Ten as a numbered list (title, year, director) for the
    prompt. Skips any slot that fails to resolve."""
    ids = [f for f in (user.fav_films or []) if f][:10]
    lines = []
    for i, tid in enumerate(ids, 1):
        b = movie_basics(tid)
        if not b:
            continue
        year = f" ({b['year']})" if b.get("year") else ""
        director = f", dir. {b['director']}" if b.get("director") else ""
        lines.append(f"{i}. {b['title']}{year}{director}")
    return "\n".join(lines)


def generate_aesthetic_text(user):
    """Call Anthropic to articulate the user's cinematic aesthetic from their Top
    Ten. Returns the paragraph (stripped). Raises on config/provider error."""
    from ai.integrations import call_and_log
    from ai.models import LLM, Orchestration, Prompt

    prompt = Prompt.objects.get(name=_PROMPT_NAME)
    llm = prompt.primary_llm or LLM.objects.filter(
        platform=LLM.Platform.ANTHROPIC
    ).first()
    if not llm or not llm.api_key:
        raise RuntimeError("No Anthropic LLM with an API key is configured.")

    body = prompt.body.replace("{{TOP_TEN}}", _top_ten_block(user))
    orch = Orchestration.objects.create(
        kind=Orchestration.Kind.AESTHETIC,
        description=f"Cinematic aesthetic — {user.email or user.pk}",
        status=Orchestration.Status.PENDING,
    )
    try:
        text, _meta = call_and_log(
            orch, llm, body, max_tokens=_MAX_TOKENS, timeout=_TIMEOUT
        )
    except Exception:
        orch.status = Orchestration.Status.FAILED
        orch.save(update_fields=["status"])
        raise
    orch.status = Orchestration.Status.COMPLETED
    orch.save(update_fields=["status"])
    return (text or "").strip()
