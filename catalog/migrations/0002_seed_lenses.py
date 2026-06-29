from django.db import migrations

# The five Lenses. Each description leads with the user-facing question,
# followed by the formal definition (per the design doc, §1).
LENSES = [
    {
        "name": "Genres",
        "slug": "genres",
        "description": (
            "What kind is it?\n\n"
            "A Genre is a transhistorical mode of filmmaking — a recurring set "
            "of conventions, subject matter, or stylistic approach that appears "
            "across unrelated eras, countries, and filmmakers, with no beginning "
            "or end."
        ),
    },
    {
        "name": "Movements",
        "slug": "movements",
        "description": (
            "What moment did it come from?\n\n"
            "A Movement is a bounded historical episode in which a specific "
            "cohort of filmmakers, working in a particular place and time, "
            "produced films united by shared aesthetics, methods, or ideology — "
            "and which has a beginning and an end."
        ),
    },
    {
        "name": "Periods",
        "slug": "periods",
        "description": (
            "When was it made?\n\n"
            "A Period is a span of time — a single year or a decade — "
            "represented by a curated selection of its most important films, "
            "organized purely by when films were released rather than by any "
            "shared style, method, or membership."
        ),
    },
    {
        "name": "Auteurs",
        "slug": "auteurs",
        "description": (
            "Who made it?\n\n"
            "An Auteur is a single director whose body of work is represented "
            "by an editorially-curated selection of their major, essential films."
        ),
    },
    {
        "name": "Lists",
        "slug": "lists",
        "description": (
            "Who vouched for it?\n\n"
            "A List is a Collection whose authority and identity derive from an "
            "external, named source — a published poll, institution, or "
            "individual tastemaker — which CineBrats references and attributes "
            "rather than authors."
        ),
    },
]


def seed_lenses(apps, schema_editor):
    Lens = apps.get_model("catalog", "Lens")
    for row in LENSES:
        Lens.objects.update_or_create(slug=row["slug"], defaults=row)


def unseed_lenses(apps, schema_editor):
    Lens = apps.get_model("catalog", "Lens")
    Lens.objects.filter(slug__in=[row["slug"] for row in LENSES]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("catalog", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_lenses, unseed_lenses),
    ]
