"""Shorten one Taste question so it fits the card.

The Taste card clamps its question to two lines; at 53 characters this one
truncated mid-word. Trimmed to 40 — under the longest question that currently
fits ("The film that taught me how to watch films", 42) — while keeping the
framing that locates the failure in the viewer rather than the film.
"""

from django.db import migrations

OLD = "The acknowledged masterpiece I've never connected with"
NEW = "The masterpiece I've never connected with"


def rename(apps, schema_editor):
    apps.get_model("accounts", "TasteQuestion").objects.filter(question=OLD).update(
        question=NEW
    )


def unrename(apps, schema_editor):
    apps.get_model("accounts", "TasteQuestion").objects.filter(question=NEW).update(
        question=OLD
    )


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0045_seed_taste_questions_two"),
    ]

    operations = [
        migrations.RunPython(rename, unrename),
    ]
