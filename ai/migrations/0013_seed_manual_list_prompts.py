"""Seed the two manual-List prompts (``lists_manual_curation`` /
``lists_manual_synthesis``) from ``pipeline_seed.json``.

These power the manual List builder: an admin generates the curation + synthesis
prompts as copy-paste blocks, runs them by hand in a chat LLM (in batches — no
single-pass constraint), and uploads the resulting JSON. The prompts carry NO
attached LLM (they're run outside the app), which the nullable
``primary_llm``/``secondary_llm`` columns already allow.

Keyed by ``name`` and idempotent (``update_or_create``); a fresh DB reseeds them
directly via 0011, which reads the same JSON.
"""

import json
from pathlib import Path

from django.db import migrations

SEED = Path(__file__).parent / "pipeline_seed.json"
NAMES = ("lists_manual_curation", "lists_manual_synthesis")


def seed(apps, schema_editor):
    Prompt = apps.get_model("ai", "Prompt")
    data = json.loads(SEED.read_text(encoding="utf-8"))
    by_name = {p["name"]: p for p in data["prompts"]}
    for name in NAMES:
        row = by_name.get(name)
        if row is None:
            continue  # seed shape changed; nothing to seed
        Prompt.objects.update_or_create(
            name=name,
            defaults={
                "description": row.get("description", ""),
                "body": row["body"],
                # Manual prompts have no LLM attached — run by hand.
                "primary_llm": None,
                "secondary_llm": None,
            },
        )


def unseed(apps, schema_editor):
    Prompt = apps.get_model("ai", "Prompt")
    Prompt.objects.filter(name__in=NAMES).delete()


class Migration(migrations.Migration):
    dependencies = [("ai", "0012_relax_lists_curation_sources")]
    operations = [migrations.RunPython(seed, unseed)]
