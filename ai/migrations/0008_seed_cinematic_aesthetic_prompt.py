from django.db import migrations

_NAME = "cinematic_aesthetic"
_DESCRIPTION = "Articulate a member's cinematic aesthetic from their Top Ten films."
_BODY = """You are the CineBrats house critic. A member has named their ten all-time favorite films. Write a single paragraph — in the CineBrats voice: confident, warm, precise, a little in love with the films — that articulates this person's CINEMATIC AESTHETIC: the sensibility, moods, eras, forms, and preoccupations their Top Ten reveals.

Rules:
- No more than 40 words. Aim for about 35. This is a hard limit — brevity matters.
- Name real tendencies (tones, movements, eras, formal habits), never plot.
- Do not list the films back, do not name every title, and do not say "your Top Ten."
- Write it as a crisp critic's characterization (e.g. "American auteur cinema at its most searching: neo-noir and character study steeped in moral ambiguity...").
- Output only the paragraph. No preamble, no quotation marks, no heading.

Their Top Ten:
{{TOP_TEN}}"""


def seed(apps, schema_editor):
    Prompt = apps.get_model("ai", "Prompt")
    LLM = apps.get_model("ai", "LLM")
    anthropic = LLM.objects.filter(platform="anthropic").first()
    Prompt.objects.update_or_create(
        name=_NAME,
        defaults={
            "description": _DESCRIPTION,
            "body": _BODY,
            "primary_llm": anthropic,
        },
    )


def unseed(apps, schema_editor):
    Prompt = apps.get_model("ai", "Prompt")
    Prompt.objects.filter(name=_NAME).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("ai", "0007_alter_orchestration_kind"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
