from django.db import migrations

# Starter menu of Home-page "Taste" questions. (question, type, position) where
# type is one of TasteQuestion.Type: "film" (a TMDB film → its poster) or
# "director" (a TMDB person → a collage of their films' posters).
_QUESTIONS = [
    ("The single best film I've ever seen", "film", 1),
    ("My favorite director of all time", "director", 2),
    ("The film I've seen more than any other", "film", 3),
    ("The one film that explains who I am", "film", 4),
    ("The film I saw way too young to handle", "film", 5),
    ("The under-seen film I push on everyone", "film", 6),
]


def seed(apps, schema_editor):
    TasteQuestion = apps.get_model("accounts", "TasteQuestion")
    for question, qtype, position in _QUESTIONS:
        TasteQuestion.objects.update_or_create(
            question=question,
            defaults={"type": qtype, "position": position, "is_active": True},
        )


def unseed(apps, schema_editor):
    TasteQuestion = apps.get_model("accounts", "TasteQuestion")
    TasteQuestion.objects.filter(
        question__in=[q for q, _, _ in _QUESTIONS]
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0038_tastequestion_tasteanswer_and_more"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
