"""Refresh ``lists_manual_synthesis`` from ``pipeline_seed.json`` — the manual
synthesis prompt now demands EXACTLY the target film count (rank the defensible
union by cross-source consensus and cut to the number) instead of "about" it,
which was letting the union run well over target (283 vs 250).

Keyed by ``name``, idempotent; a fresh DB reseeds the new text via 0011.
"""

import json
from pathlib import Path

from django.db import migrations

SEED = Path(__file__).parent / "pipeline_seed.json"
NAME = "lists_manual_synthesis"


def refresh(apps, schema_editor):
    Prompt = apps.get_model("ai", "Prompt")
    data = json.loads(SEED.read_text(encoding="utf-8"))
    row = next((p for p in data["prompts"] if p["name"] == NAME), None)
    if row is None:
        return
    Prompt.objects.filter(name=NAME).update(
        body=row["body"], description=row.get("description", "")
    )


def noop(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [("ai", "0013_seed_manual_list_prompts")]
    operations = [migrations.RunPython(refresh, noop)]
