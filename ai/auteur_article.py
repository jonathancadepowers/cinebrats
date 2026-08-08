"""Build a CineBrats Substack guide for one Auteur, section by section, from that
auteur's kept sources (Step 2 of the Substack tooling).

It writes three sections: "Why Is <Auteur> Important?" (significance and influence)
and "What Is <Auteur> Known For?" (the recurring things they do), kept deliberately
non-overlapping — each 5–7 attributed bullets — then "<Auteur>'s Essential Films"
(one entry per canon film, sorted by importance), a static "My Hot Take" placeholder
the editor fills in, "Where to Dive Deeper" (the kept DB sources, rendered in code),
and "Discussion Questions" (5–7 from the model, crediting any borrowed from a
source). The LLM only produces the prose/films/questions; Hot Take and Dive Deeper
are assembled in code. The seeded ``auteur_article`` Prompt holds the *general* voice
and quoting rules; the per-section instructions + JSON output contract are appended
in code here, so adding sections later is a code change with no re-seed. Runs async
(an ``Orchestration`` + daemon thread) like the source finder, with Anthropic
server-side web tools so it can read and quote the sources (Sections 1–2). Never
raises into the request; failures land on the Orchestration.
"""

import json
import logging
import re
import threading

from django.db import close_old_connections, connection, transaction
from django.utils.html import format_html, format_html_join

from ai.auteur_sources import _film_lines  # reuse the filmography formatter
from ai.integrations import call_and_log  # patched in tests
from ai.models import AuteurArticle, AuteurSource, Orchestration, Prompt

log = logging.getLogger(__name__)

# One LLM call that reads the sources AND web-searches per-film reviews/trailers
# for the Essential Films section — the heaviest of the three, so give it room.
_MAX_TOKENS = 8000
_TIMEOUT = 600  # seconds

# Standard, auteur-agnostic post furniture (rendered in code, not by the model).
_SUBTITLE = "TODO - Brought to you by CineBrats.com"
# The closing blurb, with the link on "check it out" (mid-sentence).
_WHAT_NOW_BLURB = (
    "CineBrats helps you build film literacy — it learns your taste, scores where "
    "you stand against the essential film canon, and charts a path deeper into the "
    "films that matter. It's free, doesn't have ads, and is built by me! I'd love "
    "for you to "
)


def start_article_generation_async(collection):
    """Create the Orchestration and generate the article in a background thread."""
    orch = Orchestration.objects.create(
        kind=Orchestration.Kind.AUTEUR_ARTICLE,
        collection=collection,
        description=f"Auteur article — {collection.name}",
        status=Orchestration.Status.PENDING,
    )
    cid = collection.pk

    def _spawn():
        threading.Thread(target=_run_generate, args=(orch.pk, cid), daemon=True).start()

    transaction.on_commit(_spawn)
    return orch


def _source_lines(sources):
    out = []
    for s in sources:
        note = f" — {s.summary}" if s.summary else ""
        out.append(f"- [{s.get_kind_display()}] {s.title} — {s.url}{note}")
    return "\n".join(out)


def _build_prompt(prompt_body, name, film_text, source_text):
    films_block = (
        "\n--- THEIR FILMS IN OUR CANON (context) ---\n" + film_text + "\n"
        if film_text
        else ""
    )
    return (
        prompt_body
        + f"\n\n--- THE AUTEUR ---\n{name}\n"
        + films_block
        + "\n--- SOURCES (use ONLY these; read them with web_fetch so you quote "
        "accurately — never invent a quote) ---\n"
        + source_text
        + "\n"
        + "\n--- SECTIONS TO WRITE ---\nWrite THREE sections. Keep 1 and 2 sharply "
        "distinct — a point that belongs in one must NOT appear in the other.\n\n"
        + f'SECTION 1 — "Why Is {name} Important?"\nThe case for why this director '
        "matters: their significance and standing, their contribution to and "
        "influence on cinema (and on other filmmakers), and what knowing their work "
        "gives a viewer. 5–7 bullets. Do NOT describe their recurring stylistic "
        "signatures, hallmarks, tics, or the characteristic things they do on screen "
        "— those belong exclusively in Section 2. This section is about importance "
        "and influence, not a catalogue of their habits.\n\n"
        + f'SECTION 2 — "What Is {name} Known For?"\nThe recurring THINGS this '
        "director routinely does that critics and audiences have noticed and "
        "commented on — their signature moves, hallmarks, tendencies, on-screen "
        "persona, and the kinds of characters, situations, or preoccupations they "
        'return to. This is the pattern-level "that\'s so {name}" material. It is '
        "NOT a list of their films, and NOT why they matter. 5–7 bullets.\n"
        + "\nFor sections 1 and 2, use a quote in a bullet whenever a source makes "
        "the point better than a plain summary would; not every bullet needs one. "
        "Every such quote's url must be one of the SOURCE URLs above.\n\n"
        + f'SECTION 3 — "{name}\'s Essential Films"\nWrite ONE entry for EVERY film '
        'listed under "THEIR FILMS IN OUR CANON" above — one entry per film, no more '
        "and no fewer, using the exact title and year given. This section needs NO "
        "web search — write it from the provided SOURCES above and your own "
        "knowledge. For each film provide:\n"
        "- description: 2–3 sentences on the film's plot and themes ONLY. Do NOT "
        "describe how it was received.\n"
        "- context: ONLY if an average WESTERN viewer would need historical, "
        "political, or cultural background to understand the film, give 1–3 sentences "
        "of it. If no such background is needed, use null. Most films will not need "
        "it — decide honestly.\n"
        "- response: 2–3 sentences (MAX) summarizing the critical and cultural "
        "response to this film, drawn from the provided SOURCES. Say whether it is an "
        "important film and why — or, if it is a minor one, why it matters less. Be "
        "measured and honest; do not inflate a lesser film.\n"
        "- rank: an integer for where this film ranks in importance WITHIN this "
        "collection, judged from how the provided sources weight the films. 1 = most "
        "important; ranks must be distinct across the films.\n\n"
        + 'SECTION 4 — "Discussion Questions"\n5–7 questions a viewer should sit with '
        "AFTER watching all of this director's essential films — about their themes, "
        "preoccupations, and what the films add up to. Make them specific to this "
        "director, not generic. If a question is drawn from or clearly inspired by "
        "one of the SOURCES, credit that source (writer/publication + url) — never "
        "present someone else's question as your own.\n"
        + "\nKeep all writing measured and plain — no hype, no purple prose.\n"
        + "\n--- OUTPUT (JSON only, no prose) ---\nReturn exactly this shape: "
        f'{{"why_important":{{"title":"Why Is {name} Important?","bullets":[{{"text":'
        '"the bullet, in plain measured prose","quote":{"text":"exact quoted words",'
        '"writer":"Writer Name","source":"Publication or source title","url":'
        f'"https://…"}}}}]}},"known_for":{{"title":"What Is {name} Known For?",'
        '"bullets":[{"text":"…"}]},'
        f'"essential_films":{{"title":"{name}\'s Essential Films","films":[{{"title":'
        '"Film Title","year":1979,"rank":1,"description":"2–3 sentences on plot and '
        'themes","context":"background or null","response":"2–3 sentences on the '
        'critical/cultural response and importance"}]}},'
        '"discussion_questions":{"title":"Discussion Questions","questions":[{"text":'
        '"the question","credit":{"writer":"Writer Name","source":"Publication",'
        '"url":"https://…"}}]}}. '
        'The bullet "quote", the film "context", and a question\'s "credit" are '
        "OPTIONAL — use null (or omit) when not applicable. Return 5–7 bullets in "
        "each of sections 1 and 2, one film entry per canon film in section 3, and "
        "5–7 discussion questions in section 4."
    )


# Ordered (json key → default heading) so rendering is deterministic.
_SECTIONS = (
    ("why_important", "Why Is {name} Important?"),
    ("known_for", "What Is {name} Known For?"),
)


def _parse(text):
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    # Valid if any bullet section, the essential-films, or the questions section is present.
    has_bullets = any(
        isinstance(data.get(key), dict) and isinstance(data[key].get("bullets"), list)
        for key, _ in _SECTIONS
    )
    ef = data.get("essential_films")
    has_films = isinstance(ef, dict) and isinstance(ef.get("films"), list)
    dq = data.get("discussion_questions")
    has_qs = isinstance(dq, dict) and isinstance(dq.get("questions"), list)
    return data if (has_bullets or has_films or has_qs) else None


def _bullet_rows(bullets):
    rows = []
    for b in bullets or []:
        if not isinstance(b, dict):
            continue
        text = (b.get("text") or "").strip()
        if not text:
            continue
        q = b.get("quote")
        if (
            isinstance(q, dict)
            and (q.get("text") or "").strip()
            and (q.get("url") or "").strip()
        ):
            # Cite the author only, never the publication.
            attrib = (q.get("writer") or q.get("source") or "").strip()
            rows.append(
                format_html(
                    '<li>{} <em>“{}” — <a href="{}" target="_blank" '
                    'rel="noopener noreferrer">{}</a></em></li>',
                    text,
                    q["text"].strip(),
                    q["url"].strip(),
                    attrib or "source",
                )
            )
        else:
            rows.append(format_html("<li>{}</li>", text))
    return rows


def _norm_title(t):
    return (t or "").strip().casefold()


def _film_worth_lines(collection):
    """Map of normalized film title -> the per-film "Worth +N Points on CineBrats"
    line (linking to the collection on canon). A film's worth is what logging it
    earns — √(membership_count) — from the live scoring index; formatted via
    fmt_points (the single source of truth). Built in Python, not by the model.
    Best-effort — a scoring hiccup just omits the lines."""
    try:
        from scoring.scoring import catalog_index, fmt_points

        idx = catalog_index()
    except Exception:
        log.exception("could not load scoring index for film worth")
        return {}
    value = idx.get("value", {})
    base = idx["weights"].base_z
    url = f"https://cinebrats.com/canon/#{collection.slug}"
    out = {}
    for m in collection.memberships.select_related("film"):
        worth = value.get(m.film_id, base)
        out[_norm_title(m.film.title)] = format_html(
            '<p><a href="{}" target="_blank" rel="noopener noreferrer">Worth +{} '
            "Points on CineBrats</a></p>",
            url,
            fmt_points(worth),
        )
    return out


def _render_films(name, section, film_worth=None):
    """Render the Essential Films section — a subtitle, then one entry per film
    sorted by importance rank: title, a per-film "Worth +N Points" line, a
    plot/themes description, optional cultural context, and a short critical/
    cultural-response summary."""
    film_worth = film_worth or {}
    if not isinstance(section, dict):
        return ""
    films = [
        f
        for f in (section.get("films") or [])
        if isinstance(f, dict) and (f.get("title") or "").strip()
    ]
    if not films:
        return ""
    films.sort(
        key=lambda f: f["rank"] if isinstance(f.get("rank"), (int, float)) else 9999
    )
    title = (section.get("title") or f"{name}'s Essential Films").strip()
    blocks = [
        format_html("<h2>{}</h2>", title),
        format_html(
            "<p><em>Here is the definitive {} canon, listed in rough, admittedly "
            "subjective order of importance.</em></p>",
            name,
        ),
    ]
    for f in films:
        ft = (f.get("title") or "").strip()
        year = f.get("year")
        rank = f.get("rank")
        heading = f"{ft} ({year})" if year else ft
        if isinstance(rank, (int, float)):
            heading = f"{int(rank)}. {heading}"
        blocks.append(format_html("<h3>{}</h3>", heading))

        worth_line = film_worth.get(_norm_title(ft))
        if worth_line:
            blocks.append(worth_line)

        desc = (f.get("description") or "").strip()
        if desc:
            blocks.append(format_html("<p>{}</p>", desc))

        ctx = (f.get("context") or "").strip()
        if ctx:
            blocks.append(format_html("<p><strong>Context:</strong> {}</p>", ctx))

        resp = (f.get("response") or "").strip()
        if resp:
            blocks.append(
                format_html(
                    "<p>{}</p>",
                    resp,
                )
            )
    return format_html_join("\n", "{}", ((b,) for b in blocks))


def _render_hot_take(name):
    """Static placeholder — the editor writes this section by hand."""
    return format_html("<h2>My Hot Take on {}</h2>\n<p>TODO</p>", name)


def _render_dive_deeper(name, sources):
    """Bulleted list of the kept (non-discarded) sources — title, link, and the
    finder's short note on what each one is."""
    rows = []
    for s in sources or []:
        summ = (getattr(s, "summary", "") or "").strip()
        if summ:
            rows.append(
                format_html(
                    '<li><a href="{}" target="_blank" rel="noopener '
                    'noreferrer">{}</a> — {}</li>',
                    s.url,
                    s.title,
                    summ,
                )
            )
        else:
            rows.append(
                format_html(
                    '<li><a href="{}" target="_blank" rel="noopener '
                    'noreferrer">{}</a></li>',
                    s.url,
                    s.title,
                )
            )
    if not rows:
        return ""
    items = format_html_join("\n", "{}", ((r,) for r in rows))
    return format_html(
        "<h2>Where to Dive Deeper into {}</h2>\n<ul>\n{}\n</ul>", name, items
    )


def _render_questions(name, section):
    if not isinstance(section, dict):
        return ""
    rows = []
    for q in section.get("questions") or []:
        if not isinstance(q, dict):
            continue
        text = (q.get("text") or "").strip()
        if not text:
            continue
        credit = q.get("credit") if isinstance(q.get("credit"), dict) else None
        attrib = ""
        url = ""
        if credit:
            url = (credit.get("url") or "").strip()
            # Cite the author only, never the publication.
            attrib = (credit.get("writer") or credit.get("source") or "").strip()
        if url:
            rows.append(
                format_html(
                    '<li>{} <em>(via <a href="{}" target="_blank" rel="noopener '
                    'noreferrer">{}</a>)</em></li>',
                    text,
                    url,
                    attrib or "source",
                )
            )
        elif attrib:
            rows.append(format_html("<li>{} <em>(via {})</em></li>", text, attrib))
        else:
            rows.append(format_html("<li>{}</li>", text))
    if not rows:
        return ""
    title = (section.get("title") or "Discussion Questions").strip()
    items = format_html_join("\n", "{}", ((r,) for r in rows))
    return format_html(
        "<h2>{}</h2>\n<p><em>Spoiler Alert: You might consider some of the questions "
        "below to be spoilers. Maybe read them AFTER you watch {}'s films?</em></p>\n"
        "<ul>\n{}\n</ul>",
        title,
        name,
        items,
    )


def _render_header(name):
    """Standard title + subtitle + a cold-open TODO the editor writes by hand."""
    return format_html(
        "<h1>A Guide to Watching the Films of {}</h1>\n<p><em>{}</em></p>\n<p>TODO</p>",
        name,
        _SUBTITLE,
    )


def _render_what_now():
    """Closing section — a TODO plus the standard CineBrats blurb, with the link on
    'check it out'."""
    return format_html(
        '<h2>What Now?</h2>\n<p>TODO.</p>\n<p>{}<a href="https://cinebrats.com" '
        'target="_blank" rel="noopener noreferrer">check it out</a>!</p>',
        _WHAT_NOW_BLURB,
    )


def _render_html(name, data, sources, film_worth=None):
    """Assemble the full article HTML in section order — a standard title/subtitle/
    cold-open header, the LLM prose sections, the Essential Films section (each film
    with its own "worth N points" canon link), a static Hot Take placeholder, the
    Dive Deeper source list (from the kept DB sources), the Discussion Questions, and
    a closing What Now? section."""
    blocks = [_render_header(name)]
    for key, default in _SECTIONS:
        section = data.get(key)
        if not isinstance(section, dict):
            continue
        rows = _bullet_rows(section.get("bullets"))
        if not rows:
            continue
        title = (section.get("title") or default.format(name=name)).strip()
        items = format_html_join("\n", "{}", ((r,) for r in rows))
        blocks.append(format_html("<h2>{}</h2>\n<ul>\n{}\n</ul>", title, items))

    films_html = _render_films(name, data.get("essential_films"), film_worth)
    if films_html:
        blocks.append(films_html)

    blocks.append(_render_hot_take(name))

    dive = _render_dive_deeper(name, sources)
    if dive:
        blocks.append(dive)

    questions = _render_questions(name, data.get("discussion_questions"))
    if questions:
        blocks.append(questions)

    blocks.append(_render_what_now())

    return format_html_join("\n\n", "{}", ((b,) for b in blocks))


def _bullet_count(data):
    total = 0
    for key, _ in _SECTIONS:
        section = data.get(key)
        if isinstance(section, dict) and isinstance(section.get("bullets"), list):
            total += len(section["bullets"])
    return total


def _film_count(data):
    ef = data.get("essential_films")
    if isinstance(ef, dict) and isinstance(ef.get("films"), list):
        return len(ef["films"])
    return 0


def _fail(orch, msg):
    orch.status = Orchestration.Status.FAILED
    orch.error = msg[:2000]
    orch.save(update_fields=["status", "error", "updated_at"])


def _run_generate(orch_pk, collection_pk):
    close_old_connections()
    try:
        from catalog.models import Collection

        orch = Orchestration.objects.get(pk=orch_pk)
        collection = Collection.objects.select_related("lens").get(pk=collection_pk)
        prompt = (
            Prompt.objects.filter(name="auteur_article")
            .select_related("primary_llm")
            .first()
        )
        if not prompt or not prompt.primary_llm or not prompt.primary_llm.api_key:
            _fail(orch, "The 'auteur_article' prompt or its LLM/API key is not set.")
            return

        # Exclusively the kept (non-discarded) sources — Step 1's curated set.
        sources = list(
            collection.auteur_sources.exclude(status=AuteurSource.Status.DISCARDED)
        )
        if not sources:
            _fail(orch, "No sources to work from — add some in Step 1 first.")
            return

        orch.status = Orchestration.Status.CURATING
        orch.save(update_fields=["status", "updated_at"])

        prompt_text = _build_prompt(
            prompt.body,
            collection.name,
            _film_lines(collection),
            _source_lines(sources),
        )
        text, _meta = call_and_log(
            orch,
            prompt.primary_llm,
            prompt_text,
            max_tokens=_MAX_TOKENS,
            timeout=_TIMEOUT,
            web_tools=True,
        )
        data = _parse(text)
        if not data:
            _fail(orch, "The model did not return usable article JSON.")
            return
        html = _render_html(
            collection.name, data, sources, _film_worth_lines(collection)
        )
        AuteurArticle.objects.update_or_create(
            collection=collection, defaults={"content": html}
        )
        orch.status = Orchestration.Status.COMPLETED
        orch.result = {"bullets": _bullet_count(data), "films": _film_count(data)}
        orch.save(update_fields=["status", "result", "updated_at"])
    except Exception as exc:  # never leak; land it on the orchestration
        log.exception("auteur article generation failed")
        try:
            orch = Orchestration.objects.get(pk=orch_pk)
            _fail(orch, f"{type(exc).__name__}: {exc}")
        except Exception:
            pass
    finally:
        connection.close()
