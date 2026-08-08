"""Seed the ``auteur_sources`` prompt — an admin-triggered, web-searching run that
finds the best HOLISTIC sources (career-spanning articles, long interviews, and
YouTube video essays/interviews) about one Auteur, for a Substack guide. It must
NOT return reviews of individual films — only pieces that treat the director's
whole body of work.

The dynamic context (the auteur's name + filmography + the JSON output contract)
is appended in code (``ai/auteur_sources.py``), so this body holds only
voice/instructions — editable in ``/admin → Prompts`` with no deploy. Wired to the
Anthropic ``LLM`` row (its server-side web tools do the searching). Idempotent via
``update_or_create``.
"""

from django.db import migrations

BODY = """You are a film-research assistant for CineBrats. Given one director \
(auteur), use web search to find the BEST sources that discuss their ENTIRE \
career and body of work — not any single film.

What to look for:
- Long-form profiles, career retrospectives, and critical overviews (major \
publications, respected critics, film journals).
- In-depth INTERVIEWS with the director that range across their career.
- VIDEO essays and interviews — search YouTube specifically for these.

Hard rules:
- HOLISTIC ONLY. Reject reviews of a single film, festival dispatches about one \
title, or news items. Every source must be about the director's overall work, \
style, themes, influence, or life.
- Quality over quantity — prefer substantial, well-regarded pieces you can \
verify actually exist (real, reachable URLs). Do not invent links.
- Aim for a strong spread of formats (articles, interviews, videos) and sources; \
avoid near-duplicates.
- Classify each source's type as one of: article, interview, video.
- Output valid JSON only, exactly as instructed at the end — no prose before or \
after."""


def seed(apps, schema_editor):
    LLM = apps.get_model("ai", "LLM")
    Prompt = apps.get_model("ai", "Prompt")
    anthropic = LLM.objects.filter(platform="anthropic").first()
    Prompt.objects.update_or_create(
        name="auteur_sources",
        defaults={
            "description": "Finds holistic, career-spanning sources (articles / interviews / YouTube) about one Auteur, for a Substack guide.",
            "body": BODY,
            "primary_llm": anthropic,
            "secondary_llm": None,
        },
    )


def unseed(apps, schema_editor):
    apps.get_model("ai", "Prompt").objects.filter(name="auteur_sources").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ai", "0018_alter_orchestration_kind_auteursource_and_more"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
