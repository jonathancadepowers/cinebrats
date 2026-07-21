from django.db import migrations

# Curated starter set of "About Me" questions. (question, type) where type is
# one of ProfileQuestion.Type: "text" (free answer) or "film" (TMDB picker).
_QUESTIONS = [
    ("Greatest Director", "text"),
    ("Favorite Film", "film"),
    ("Most Overrated Film", "film"),
    ("Most Underrated Film", "film"),
    ("Desert Island Film", "film"),
    ("Guilty Pleasure", "film"),
    ("Best Film of the Century", "film"),
    ("The Film That Made Me a Cinephile", "film"),
    ("Favorite Screenwriter", "text"),
    ("Favorite Cinematographer", "text"),
]


def seed(apps, schema_editor):
    ProfileQuestion = apps.get_model("accounts", "ProfileQuestion")
    for question, qtype in _QUESTIONS:
        ProfileQuestion.objects.update_or_create(
            question=question, defaults={"type": qtype}
        )


def unseed(apps, schema_editor):
    ProfileQuestion = apps.get_model("accounts", "ProfileQuestion")
    ProfileQuestion.objects.filter(
        question__in=[q for q, _ in _QUESTIONS]
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0023_profilequestion_user_birth_year_user_country_and_more"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
