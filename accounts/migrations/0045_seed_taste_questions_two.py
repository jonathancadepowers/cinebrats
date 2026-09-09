"""Second set of Home-page "Taste" questions, taking the menu from 6 to 12.

The first six (accounts/0039) lean on verdicts — the best, the favorite. These
six lean on behaviour and revision instead: what you got wrong, what you avoid,
what you argue about. Together they give a member twelve to answer, which the
Taste grid shows as two rows of six.
"""

from django.db import migrations

_QUESTIONS = [
    ("The film I was wrong about the first time", "film"),
    ("The masterpiece I've never connected with", "film"),
    ("The film I love but won't watch again", "film"),
    ("The famous film I still haven't seen", "film"),
    ("The film I've argued about the most", "film"),
    ("The film that taught me how to watch films", "film"),
]


def seed(apps, schema_editor):
    TasteQuestion = apps.get_model("accounts", "TasteQuestion")
    for question, qtype in _QUESTIONS:
        TasteQuestion.objects.update_or_create(
            question=question,
            defaults={"type": qtype, "is_active": True},
        )


def unseed(apps, schema_editor):
    TasteQuestion = apps.get_model("accounts", "TasteQuestion")
    TasteQuestion.objects.filter(question__in=[q for q, _ in _QUESTIONS]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0044_drop_profile_questions_cap_bio"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
