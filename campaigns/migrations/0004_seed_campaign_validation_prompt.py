"""Seed the ``campaign_validation`` AI prompt (appears in /admin → Prompts).

A basic sanity check for an add/replace campaign: does the proposed film plausibly
belong in the target collection? Returns a machine-readable decision line plus a
short human justification. Idempotent (keyed by name); attached to the Anthropic
LLM if one is seeded (its api_key is entered per-environment in /admin).
"""

from django.db import migrations

BODY = """You are a film-canon editor for CineBrats. A community member has proposed \
changing a curated Collection by adding a film. Judge only whether the film \
*plausibly belongs* — a basic sanity check, not a deep curation decision. Accept \
anything defensibly within the Collection's scope; reject only clear mismatches \
(for example, adding a modern Hollywood blockbuster to "French New Wave").

COLLECTION
Name: {{COLLECTION_NAME}}
Lens: {{LENS_NAME}}
Definition: {{COLLECTION_DEFINITION}}

PROPOSED FILM
{{PROPOSED_FILM}}

Respond with EXACTLY one decision line first, on its own line:
[[DECISION: ACCEPTED]]
or
[[DECISION: REJECTED]]
Then, on the following line(s), a warm 1–2 sentence justification the member will \
read. Do not add anything else."""


def seed(apps, schema_editor):
    Prompt = apps.get_model("ai", "Prompt")
    LLM = apps.get_model("ai", "LLM")
    anthropic = LLM.objects.filter(platform="anthropic").first()
    Prompt.objects.update_or_create(
        name="campaign_validation",
        defaults={
            "description": "Sanity-check a campaign's proposed film against its Collection.",
            "body": BODY,
            "primary_llm": anthropic,
            "secondary_llm": None,
        },
    )


def unseed(apps, schema_editor):
    apps.get_model("ai", "Prompt").objects.filter(
        name="campaign_validation"
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("campaigns", "0003_campaignnotification_and_more"),
        ("ai", "0015_alter_orchestration_kind"),
    ]

    operations = [migrations.RunPython(seed, unseed)]
