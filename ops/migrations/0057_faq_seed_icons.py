from django.db import migrations

# Inline SVGs (stroke=currentColor so they inherit the question's ink color).
_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{}</svg>'

COMPASS = _SVG.format('<circle cx="12" cy="12" r="10"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/>')
LAYERS = _SVG.format('<polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/>')
CHART = _SVG.format('<line x1="6" y1="20" x2="6" y2="14"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="18" y1="20" x2="18" y2="10"/>')
FUNNEL = _SVG.format('<polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/>')
USER = _SVG.format('<path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>')
LIST = _SVG.format('<line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/>')
CALENDAR = _SVG.format('<rect x="3" y="4" width="18" height="18" rx="2" ry="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/>')

# (substring that identifies the question) -> icon
ICONS = [
    ("What is CineBrats", COMPASS),
    ("difference between a Lens", LAYERS),
    ("Cinephilia Score and how is it calculated", CHART),
    ("selected for inclusion within a Collection", FUNNEL),
    ("Auteurs and their works", USER),
    ("How do Lists work", LIST),
    ("How often are new", CALENDAR),
]


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for f in Faq.objects.all():
        for needle, svg in ICONS:
            if needle in f.question:
                f.icon = svg
                f.save(update_fields=["icon"])
                break


def backward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.update(icon="")


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0056_faq_icon"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
