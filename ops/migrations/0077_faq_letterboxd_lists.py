"""Extend the "How do I import my ratings from Letterboxd?" FAQ to cover the
lists-into-Tracks step of the import — same slug, new answer body. FAQ
presence is unaffected; only ``config_manifest.py``'s slug check matters
there, and that slug is untouched."""

from django.db import migrations

SLUG = "how-do-i-import-my-ratings-from-letterboxd"
ANSWER = """Head to [Settings &rarr; Data Import](/settings/#data-import) &mdash; it's a five-step flow that turns a Letterboxd export into logged films (and lists) on CineBrats.

### Get your export

Go to your [Letterboxd export page](https://letterboxd.com/user/exportdata/) and download your data &mdash; Letterboxd emails you a `.zip` file. That's the file you upload here; nothing else works.

### Choose a rating mapping

Letterboxd rates on a 0.5&ndash;5 star scale; CineBrats rates 0&ndash;1. Before uploading, pick whichever of the three built-in mappings sounds like how you actually rate on Letterboxd &mdash; **Even** if you're not sure, **Generous** if your ratings cluster around 3&ndash;4 stars, or **Strict** if you rate harshly. Whichever you pick applies to every film in the import.

### What happens to each film

- A film you rated on Letterboxd is logged on CineBrats at the converted rating.
- A film you watched but never rated is still logged &mdash; just without a rating. At the end of the import you can download a `.csv` of every one of these, so you can go back and rate them here if you want to.
- A film already logged on CineBrats is left untouched &mdash; the import never overwrites an existing log.
- A film with **no watch date** on Letterboxd is marked **backdated** here. A film **with** a watch date keeps that date as its CineBrats watch date and is **not** backdated.

### What happens to your lists

Every list you **created** on Letterboxd (not ones you only liked or saved) comes over too &mdash; each becomes its own CineBrats Track, holding the same films in the same order, on your [profile page](/profile/) under the Tracks tab. Re-running an import later won't duplicate a list you've already brought over &mdash; it's matched by name and reused.

### Where it shows up

Non-backdated films appear on your [profile page](/profile/), under the Activity tab, filed by the month and year you actually watched them. If a film belongs to the canon, logging it raises your [Cinephilia Score](/guide/#what-is-a-cinephilia-score-and-how-is-it-calculate) &mdash; and any import that changes your score shows up on the Scoring Timeline, also on your profile page.

### A few limits

Only one import can run at a time &mdash; starting a new one while another is still going isn't allowed. And your export file needs to actually be a Letterboxd export (a `.zip` containing `diary.csv`, `ratings.csv`, or `watched.csv`) &mdash; anything else is rejected before the import starts, with a clear reason why."""


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.filter(slug=SLUG).update(answer=ANSWER)


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0076_faq_letterboxd_import"),
    ]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
