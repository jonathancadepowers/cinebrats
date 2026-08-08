"""Seed the ``auteur_article`` prompt — the general voice + quoting rules for the
Substack auteur guide (Step 2). The article is written section by section; the
per-section instruction, the source list, and the JSON output contract are appended
in code (``ai/auteur_article.py``), so this body holds only the rules that apply to
every section — editable in ``/admin → Prompts`` with no deploy. Wired to the
Anthropic ``LLM`` row (its server-side web tools read the sources to quote them).
Idempotent via ``update_or_create``.
"""

from django.db import migrations

BODY = """You are helping write a CineBrats Substack guide about a film director \
(auteur). The article is written one section at a time; you will be told which \
section to write and given the sources to work from.

Voice and rules for everything you write:
- Measured and plain. Use simple, clean sentences. Do NOT be flashy or clever. No \
purple prose, no hype, no rhetorical questions, no throat-clearing. State things \
directly and let the facts carry the weight.
- Ground every claim in the provided sources. If the sources do not support a \
point, leave it out. Do not invent facts.
- QUOTING: Quote only words that actually appear in the provided sources — never \
fabricate a quote or present a paraphrase as an exact quote. For every quote you \
use, give the exact quoted words, the writer's name, the title of the source, and \
the source's URL, so it can be rendered as a link that opens in a new tab. If you \
cannot attribute a quote to one of the provided sources with its URL, do not use \
it.
- Prefer a good quote over your own summary when a source states the point well, \
but do not force a quote where a plain sentence is clearer."""


def seed(apps, schema_editor):
    LLM = apps.get_model("ai", "LLM")
    Prompt = apps.get_model("ai", "Prompt")
    anthropic = LLM.objects.filter(platform="anthropic").first()
    Prompt.objects.update_or_create(
        name="auteur_article",
        defaults={
            "description": "General voice + quoting rules for the Substack auteur guide (Step 2); section spec appended in code.",
            "body": BODY,
            "primary_llm": anthropic,
            "secondary_llm": None,
        },
    )


def unseed(apps, schema_editor):
    apps.get_model("ai", "Prompt").objects.filter(name="auteur_article").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ai", "0020_alter_orchestration_kind_auteurarticle"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
