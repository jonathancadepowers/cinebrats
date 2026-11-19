"""Thin per-platform LLM callers + audit logging.

For now this powers the "Send Test Prompt" button: a quick connectivity check
that sends a one-off confirmation code and verifies the model echoes it. Every
send/response is persisted — an ``Orchestration`` (kind=connectivity_test) plus
a ``to_llm`` and a ``from_llm`` ``LLMLog`` — so the full pipeline's audit trail
starts here. SDKs are imported lazily so the app boots even if one isn't
installed.
"""

import secrets

# Generous cap: reasoning models may spend tokens thinking before the tiny echo.
_TEST_MAX_TOKENS = 1024
_TEST_TIMEOUT = 30  # seconds — keep a stuck call from hanging the request


def _make_code():
    return "CINEBRATS-OK-" + secrets.token_hex(4).upper()


def _test_prompt(code):
    return (
        "This is an automated connectivity test for an API integration. "
        "Do not perform any task and do not add any explanation. "
        f"Reply with exactly this confirmation code and nothing else: {code}"
    )


def _trim(text, limit=300):
    text = (text or "").replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"


def call_and_log(
    orchestration,
    llm,
    prompt_text,
    max_tokens=_TEST_MAX_TOKENS,
    timeout=_TEST_TIMEOUT,
    web_tools=False,
):
    """Send ``prompt_text`` to ``llm``, recording a ``to_llm`` then a ``from_llm``
    LLMLog on ``orchestration``. Returns ``(text, meta)``. On a provider error,
    logs the error as the ``from_llm`` leg and re-raises so the caller can mark
    the run failed. ``max_tokens``/``timeout`` default to the small test values;
    real pipeline stages pass larger ones. ``web_tools=True`` gives the model
    live web search/fetch — the searches and fetches it performs are recorded in
    the logged reply so the run's source access is auditable."""
    from .models import LLMLog

    sent = LLMLog.objects.create(
        orchestration=orchestration,
        llm=llm,
        direction=LLMLog.Direction.TO_LLM,
        body=prompt_text,
    )
    try:
        text, meta = _dispatch(
            llm,
            prompt_text,
            max_tokens=max_tokens,
            timeout=timeout,
            web_tools=web_tools,
        )
    except Exception as exc:
        LLMLog.objects.create(
            orchestration=orchestration,
            llm=llm,
            direction=LLMLog.Direction.FROM_LLM,
            related=sent,
            body=f"{type(exc).__name__}: {_trim(str(exc))}",
            status="error",
        )
        raise
    LLMLog.objects.create(
        orchestration=orchestration,
        llm=llm,
        direction=LLMLog.Direction.FROM_LLM,
        related=sent,
        body=_web_activity_header(meta.get("tool_activity")) + (text or ""),
        input_tokens=meta.get("input_tokens"),
        output_tokens=meta.get("output_tokens"),
        stop_reason=meta.get("stop_reason") or "",
        status="ok",
    )
    return text, meta


def _web_activity_header(activity):
    """A compact, human-readable header listing the web searches/fetches a model
    performed, prepended to the logged reply for the audit trail."""
    if not activity:
        return ""
    lines = "\n".join(f"  [{kind}] {detail}" for kind, detail in activity)
    return f"── web tools used ({len(activity)}) ──\n{lines}\n\n"


def test_llm(llm):
    """Send a tiny test prompt to the LLM's provider, log the exchange, and check
    it echoes a one-off code. Returns ``(status, message)`` with status in
    ``{"ok", "warn", "error"}``. Never raises."""
    from .models import LLMLog, Orchestration

    if not llm.api_key:
        return ("error", "No API key is stored for this LLM — add one first.")

    code = _make_code()
    prompt = _test_prompt(code)
    label = f"{llm.get_platform_display()} ({llm.model})"

    orch = Orchestration.objects.create(
        kind=Orchestration.Kind.CONNECTIVITY_TEST,
        description=f"Connectivity test — {label}",
        status=Orchestration.Status.PENDING,
    )
    sent = LLMLog.objects.create(
        orchestration=orch,
        llm=llm,
        direction=LLMLog.Direction.TO_LLM,
        body=prompt,
    )

    try:
        text, meta = _dispatch(llm, prompt)
    except Exception as exc:
        detail = f"{type(exc).__name__}: {_trim(str(exc))}"
        LLMLog.objects.create(
            orchestration=orch,
            llm=llm,
            direction=LLMLog.Direction.FROM_LLM,
            related=sent,
            body=detail,
            status="error",
        )
        orch.status = Orchestration.Status.FAILED
        orch.error = detail
        orch.save()
        return ("error", f"{label} failed — {detail}")

    text = (text or "").strip()
    result = "ok" if code in text else ("warn" if text else "empty")
    LLMLog.objects.create(
        orchestration=orch,
        llm=llm,
        direction=LLMLog.Direction.FROM_LLM,
        related=sent,
        body=text,
        input_tokens=meta.get("input_tokens"),
        output_tokens=meta.get("output_tokens"),
        status=result,
        stop_reason=meta.get("stop_reason") or "",
    )

    if result == "ok":
        orch.status = Orchestration.Status.COMPLETED
        orch.save()
        return (
            "ok",
            f"Success — {label} responded with the expected confirmation code.",
        )
    if result == "warn":
        orch.status = Orchestration.Status.COMPLETED
        orch.save()
        return (
            "warn",
            f"Connected to {label}, but the reply didn't contain the test code. Got: {text[:200]}",
        )
    orch.status = Orchestration.Status.FAILED
    orch.error = "Empty response."
    orch.save()
    return ("error", f"{label} returned an empty response.")


# Anthropic server-side web tools (dynamic-filtering variants; require Opus 4.6+
# / Sonnet 4.6+). They run on Anthropic's side — no client tool loop — but a
# tool-heavy turn can stop with `pause_turn`, which we continue below.
_ANTHROPIC_WEB_TOOLS = [
    {"type": "web_search_20260209", "name": "web_search"},
    {"type": "web_fetch_20260209", "name": "web_fetch"},
]
_MAX_PAUSE_CONTINUATIONS = 6


def _dispatch(
    llm, prompt, max_tokens=_TEST_MAX_TOKENS, timeout=_TEST_TIMEOUT, web_tools=False
):
    if llm.platform == llm.Platform.ANTHROPIC:
        return _call_anthropic(llm, prompt, max_tokens, timeout, web_tools)
    if llm.platform == llm.Platform.OPENAI:
        return _call_openai(llm, prompt, max_tokens, timeout, web_tools)
    if llm.platform == llm.Platform.GOOGLE:
        return _call_google(llm, prompt, max_tokens, timeout, web_tools)
    raise ValueError(f"Unknown platform: {llm.platform}")


def _call_anthropic(
    llm, prompt, max_tokens=_TEST_MAX_TOKENS, timeout=_TEST_TIMEOUT, web_tools=False
):
    import anthropic

    client = anthropic.Anthropic(api_key=llm.api_key, timeout=timeout)
    kwargs = {}
    if web_tools:
        kwargs["tools"] = _ANTHROPIC_WEB_TOOLS

    messages = [{"role": "user", "content": prompt}]
    text_parts, activity = [], []
    input_tokens = output_tokens = 0
    stop_reason = None
    container_id = None  # server container spun up by web_fetch dynamic filtering

    for _ in range(_MAX_PAUSE_CONTINUATIONS):
        create_kwargs = {
            "model": llm.model,
            "max_tokens": max_tokens,
            "messages": messages,
            **kwargs,
        }
        # web_fetch (dynamic filtering) runs in a server container. Once one
        # exists, a pause_turn continuation MUST reference it, or the API 400s:
        # "container_id is required when there are pending tool uses generated by
        # code execution with tools."
        if container_id:
            create_kwargs["container"] = container_id
        resp = client.messages.create(**create_kwargs)
        _c = getattr(resp, "container", None)
        if _c is not None:
            container_id = getattr(_c, "id", None) or container_id
        for block in resp.content:
            bt = getattr(block, "type", "")
            if bt == "text":
                text_parts.append(block.text)
            elif bt == "server_tool_use":
                inp = getattr(block, "input", None) or {}
                name = getattr(block, "name", "")
                if name == "web_search":
                    activity.append(("search", inp.get("query", "")))
                elif name == "web_fetch":
                    activity.append(("fetch", inp.get("url", "")))
        try:
            input_tokens += resp.usage.input_tokens
            output_tokens += resp.usage.output_tokens
        except Exception:
            pass
        stop_reason = resp.stop_reason
        if stop_reason == "pause_turn":
            # Server hit its tool-iteration cap mid-turn; re-send to resume.
            messages.append({"role": "assistant", "content": resp.content})
            continue
        break

    meta = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "stop_reason": stop_reason,
        "tool_activity": activity,
    }
    return "".join(text_parts), meta


def _call_openai(
    llm, prompt, max_tokens=_TEST_MAX_TOKENS, timeout=_TEST_TIMEOUT, web_tools=False
):
    from openai import OpenAI

    client = OpenAI(api_key=llm.api_key, timeout=timeout)

    if web_tools:
        # Hosted web search lives on the Responses API (not chat.completions).
        resp = client.responses.create(
            model=llm.model,
            input=prompt,
            tools=[{"type": "web_search"}],
            max_output_tokens=max_tokens,
        )
        text = resp.output_text or ""
        meta = {}
        try:
            meta = {
                "input_tokens": resp.usage.input_tokens,
                "output_tokens": resp.usage.output_tokens,
                "stop_reason": getattr(resp, "status", ""),
            }
        except Exception:
            pass
        activity = []
        try:
            for item in resp.output or []:
                if getattr(item, "type", "") == "web_search_call":
                    act = getattr(item, "action", None)
                    query = getattr(act, "query", "") if act is not None else ""
                    activity.append(("search", query or ""))
        except Exception:
            pass
        if activity:
            meta["tool_activity"] = activity
        return text, meta

    resp = client.chat.completions.create(
        model=llm.model,
        messages=[{"role": "user", "content": prompt}],
        max_completion_tokens=max_tokens,
    )
    text = resp.choices[0].message.content or ""
    meta = {}
    try:
        meta = {
            "input_tokens": resp.usage.prompt_tokens,
            "output_tokens": resp.usage.completion_tokens,
            "stop_reason": resp.choices[0].finish_reason,
        }
    except Exception:
        pass
    return text, meta


_GOOGLE_NO_QUERIES = "on — Google reported no queries for this reply"


def _call_google(
    llm, prompt, max_tokens=_TEST_MAX_TOKENS, timeout=_TEST_TIMEOUT, web_tools=False
):
    from google import genai
    from google.genai import types

    # The timeout is enforced (the SDK takes it in milliseconds): without one a
    # stalled call never returns, and a batch of per-film calls would hang on
    # it. ``max_tokens`` is still NOT applied — on this platform the output
    # limit also counts the model's own reasoning, so a cap sized for the reply
    # can cut the reply off.
    client = genai.Client(
        api_key=llm.api_key,
        http_options=types.HttpOptions(timeout=int(timeout * 1000)),
    )
    kwargs = {}
    if web_tools:
        # Google Search, run by the model as it sees fit. This flag used to be
        # accepted and ignored on this platform, so a caller asking for web
        # search got a plain call and no sign of it.
        kwargs["config"] = types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())]
        )
    resp = client.models.generate_content(model=llm.model, contents=prompt, **kwargs)
    text = resp.text or ""
    meta = {}
    try:
        u = resp.usage_metadata
        meta = {
            "input_tokens": u.prompt_token_count,
            "output_tokens": u.candidates_token_count,
            "stop_reason": str(resp.candidates[0].finish_reason)
            if resp.candidates
            else "",
        }
    except Exception:
        pass
    if web_tools:
        queries = []
        try:
            queries = resp.candidates[0].grounding_metadata.web_search_queries or []
        except Exception:
            pass
        # Google lists its queries with some replies and not others: a reply
        # that is JSON rather than cited prose has come back with no search
        # metadata at all, though the search plainly ran. The log says the
        # search was on either way, so a researched call can be told apart.
        meta["tool_activity"] = [("search", str(q)) for q in queries] or [
            ("search", _GOOGLE_NO_QUERIES)
        ]
    return text, meta
