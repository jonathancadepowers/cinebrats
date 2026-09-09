"""Seed the "How do I import my ratings from Letterboxd?" FAQ.

Broadens what used to be a one-time "Before we start…" confirmation modal on
/settings (removed in the same change — the whole flow is explained here
instead, permanently, rather than only shown once per import attempt).
FAQ presence is checked in ``ops/config_manifest.py`` (this specific slug)."""

from django.db import migrations
from django.db.models import Max

SLUG = "how-do-i-import-my-ratings-from-letterboxd"
QUESTION = "How do I import my ratings from Letterboxd?"
ANSWER = """Head to [Settings &rarr; Data Import](/settings/#data-import) &mdash; it's a five-step flow that turns a Letterboxd export into logged films on CineBrats.

### Get your export

Go to your [Letterboxd export page](https://letterboxd.com/user/exportdata/) and download your data &mdash; Letterboxd emails you a `.zip` file. That's the file you upload here; nothing else works.

### Choose a rating mapping

Letterboxd rates on a 0.5&ndash;5 star scale; CineBrats rates 0&ndash;1. Before uploading, pick whichever of the three built-in mappings sounds like how you actually rate on Letterboxd &mdash; **Even** if you're not sure, **Generous** if your ratings cluster around 3&ndash;4 stars, or **Strict** if you rate harshly. Whichever you pick applies to every film in the import.

### What happens to each film

- A film you rated on Letterboxd is logged on CineBrats at the converted rating.
- A film you watched but never rated is still logged &mdash; just without a rating. At the end of the import you can download a `.csv` of every one of these, so you can go back and rate them here if you want to.
- A film already logged on CineBrats is left untouched &mdash; the import never overwrites an existing log.
- A film with **no watch date** on Letterboxd is marked **backdated** here. A film **with** a watch date keeps that date as its CineBrats watch date and is **not** backdated.

### Where it shows up

Non-backdated films appear on your [profile page](/profile/), under the Activity tab, filed by the month and year you actually watched them. If a film belongs to the canon, logging it raises your [Cinephilia Score](/guide/#what-is-a-cinephilia-score-and-how-is-it-calculate) &mdash; and any import that changes your score shows up on the Scoring Timeline, also on your profile page.

### A few limits

Only one import can run at a time &mdash; starting a new one while another is still going isn't allowed. And your export file needs to actually be a Letterboxd export (a `.zip` containing `diary.csv`, `ratings.csv`, or `watched.csv`) &mdash; anything else is rejected before the import starts, with a clear reason why."""


def seed(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    mx = Faq.objects.aggregate(m=Max("order"))["m"] or 0
    Faq.objects.get_or_create(
        slug=SLUG,
        defaults={"question": QUESTION, "answer": ANSWER, "order": mx + 1},
    )


def unseed(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.filter(slug=SLUG).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0075_faq_trim_social_feed_line"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
