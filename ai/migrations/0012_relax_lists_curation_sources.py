"""Refresh the ``lists_curation`` prompt body from ``pipeline_seed.json``.

The prior wording hard-gated on reaching 100% of the named sources: if the model
couldn't read even one (many are JavaScript-rendered, truncated, or bot-blocked
to web_fetch), it was told to hard-stop with [[STATUS: INSUFFICIENT]] and build
nothing. The relaxed wording tells it to try every source (searching when a URL
fails) but to move on and curate from what it *could* reach, reserving
INSUFFICIENT for when too little is reachable to build responsibly.

Prompts are DB-editable, so this migration only needs to refresh the existing
prod row; a fresh DB reseeds the new text directly via 0011 (both read the same
JSON). Keyed by ``name`` and idempotent.
"""

import json
from pathlib import Path

from django.db import migrations

SEED = Path(__file__).parent / "pipeline_seed.json"
PROMPT_NAME = "lists_curation"


def refresh(apps, schema_editor):
    Prompt = apps.get_model("ai", "Prompt")
    data = json.loads(SEED.read_text(encoding="utf-8"))
    row = next((p for p in data["prompts"] if p["name"] == PROMPT_NAME), None)
    if row is None:
        return  # seed shape changed; nothing to refresh
    # Only touch a row that already exists (seeded by 0011). If it's somehow
    # missing, 0011's reseed path owns creation — don't duplicate it here.
    Prompt.objects.filter(name=PROMPT_NAME).update(
        body=row["body"], description=row.get("description", "")
    )


def noop(apps, schema_editor):
    # Prompt text is not a schema object worth restoring on reverse; leave as-is.
    pass


class Migration(migrations.Migration):
    dependencies = [("ai", "0011_seed_pipeline_config")]
    operations = [migrations.RunPython(refresh, noop)]
