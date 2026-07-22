"""Seed the collection-build pipeline's config so it's reproducible and survives
a DB reset (nothing here was seeded before, so a wipe left prod with no LLMs or
prompts). Data lives in ``pipeline_seed.json`` beside this file.

API keys are deliberately NOT seeded — they're per-environment secrets entered in
/admin. ``update_or_create`` refreshes model names / prompt bodies without
touching an ``api_key`` that's already been set.
"""

import json
from pathlib import Path

from django.db import migrations

SEED = Path(__file__).parent / "pipeline_seed.json"


def seed(apps, schema_editor):
    LLM = apps.get_model("ai", "LLM")
    Prompt = apps.get_model("ai", "Prompt")
    data = json.loads(SEED.read_text(encoding="utf-8"))

    for row in data["llms"]:
        # api_key omitted on purpose (secret, entered in /admin). On an existing
        # row update_or_create leaves the stored key untouched; on a fresh row it
        # defaults to blank.
        LLM.objects.update_or_create(
            platform=row["platform"],
            defaults={
                "model": row["model"],
                "platform_console_url": row.get("platform_console_url", ""),
            },
        )

    by_platform = {llm.platform: llm for llm in LLM.objects.all()}
    for row in data["prompts"]:
        Prompt.objects.update_or_create(
            name=row["name"],
            defaults={
                "description": row.get("description", ""),
                "body": row["body"],
                "primary_llm": by_platform.get(row["primary_llm"]),
                "secondary_llm": by_platform.get(row["secondary_llm"]),
            },
        )


def unseed(apps, schema_editor):
    # Remove the seeded prompts (they hold no secrets). LLM rows are left in
    # place — a user may have added api_keys that must not be destroyed on a
    # reverse migration.
    Prompt = apps.get_model("ai", "Prompt")
    data = json.loads(SEED.read_text(encoding="utf-8"))
    Prompt.objects.filter(name__in=[p["name"] for p in data["prompts"]]).delete()


class Migration(migrations.Migration):
    dependencies = [("ai", "0010_delete_cinematic_aesthetic_prompt")]
    operations = [migrations.RunPython(seed, unseed)]
