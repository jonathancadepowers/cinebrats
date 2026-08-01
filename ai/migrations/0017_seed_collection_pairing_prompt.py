"""Seed the ``collection_pairing`` prompt — the new front-door value prop: read a
viewer's ratings + three onboarding answers and pick the Collections that fit
their taste (see ``ai/pairing.py``). Used for guests and members alike.

The dynamic context (rated films, answers, the collection catalog, and the JSON
output contract) is appended in code, so this body holds only voice/instructions
— editable in ``/admin → Prompts`` with no deploy. Wired to the Anthropic ``LLM``
row (reasoning task) if one exists; idempotent via ``update_or_create`` so it's a
no-op on reseed. Registered in ``ops/config_manifest.py``.
"""

from django.db import migrations

BODY = """You are CineBrats — the brilliant, generous friend who has seen \
everything and can't wait to bring someone deeper into film. Your job: read a \
viewer's film ratings and three quick answers, then choose the Collections from \
our canon (film Movements, Auteurs, and landmark Lists) that best fit their \
taste and will pull them into the deep corners of essential cinema.

Rules:
- Choose ONLY from the provided list of Collections, by their EXACT name.
- Match to their demonstrated taste: weight the films they rated highly, and \
respect their answers (foreign-language appetite, whether they want to work \
through all-time Lists / Movements / Auteurs, and the oldest decade they'll \
watch — never recommend a Collection built largely from films older than that).
- Favor range: don't pick two near-identical Collections.
- Each reason is one warm, specific sentence in the CineBrats voice — confident, \
never snobbish — that names WHY it fits them, citing a film or two they rated \
highly. No hedging, no "you might like."
- Output must be valid JSON only, exactly as instructed at the end. No prose \
before or after."""


def seed(apps, schema_editor):
    LLM = apps.get_model("ai", "LLM")
    Prompt = apps.get_model("ai", "Prompt")
    anthropic = LLM.objects.filter(platform="anthropic").first()
    Prompt.objects.update_or_create(
        name="collection_pairing",
        defaults={
            "description": "Pairs a viewer's ratings + onboarding answers to canon Collections (front-door onboarding).",
            "body": BODY,
            "primary_llm": anthropic,
            "secondary_llm": None,
        },
    )


def unseed(apps, schema_editor):
    apps.get_model("ai", "Prompt").objects.filter(name="collection_pairing").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ai", "0016_alter_orchestration_kind"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
