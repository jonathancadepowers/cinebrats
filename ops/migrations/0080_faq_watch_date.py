"""Explain the two dates a logged film carries.

Every film in a member's log has a LOG DATE (when they told us, which is when
the score moved) and a WATCH DATE (the day they actually saw it, which can be
any day in the past, or unknown). Nothing in the Guide said so, and the two are
easy to conflate — especially now that the Activity diary is ordered by one and
the Scoring Timeline by the other.
"""

from django.db import migrations
from django.db.models import Max

SLUG = "when-did-i-watch-this"
QUESTION = "What's the difference between when I logged a film and when I watched it?"

ANSWER = """Every film in your log carries two dates, and they answer different questions.

**The log date** is when you told CineBrats about the film. You can't change it, because it's a matter of record: it's the moment your Cinephilia Score moved. That's why your **Scoring Timeline** is ordered by log date — it's the history of your score, not of your viewing.

**The watch date** is the day you actually saw the film. It's yours to set, and it can be any day in the past. That's what your **Activity** diary is ordered by, because a diary of watching should be a chronology of watching.

For most films the two are the same day: you watch something, you log it, and you never think about this again. The interesting case is everything else — the hundreds of films you saw long before you ever found this site.

### Setting it

When you log a film from its modal, it assumes you watched it today. If you didn't, hit **change** and pick the day. There's also **I don't remember**, which is the honest answer for a film you know you've seen but couldn't date to save your life.

You can change it whenever you like: reopen any film you've logged, open the log panel, and set the date. Changing it moves the film around in your diary — it doesn't touch your score, because your score didn't change, only your record of when you watched.

The [batch logger](/logger/) doesn't ask. It's built for logging a lot of films quickly, so it assumes today; open a film's modal afterwards if you want to correct one.

### Films with no watch date

A film with no watch date still counts. It's still seen, it still scores, it still fills in a Collection. It simply has no place in a chronology, so instead of guessing, those films are collected at the bottom of your Activity under **A Long Time Ago, Before Records Were Kept**, listed alphabetically.

If you bring your history over from Letterboxd, your diary dates come with it — those become watch dates. A film Letterboxd only knew you'd rated, with no date attached, arrives with no watch date rather than pretending you watched it the day you imported."""


def seed(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    # Sits with the other "how does this work" entries, after the score.
    mx = Faq.objects.aggregate(m=Max("order"))["m"] or 0
    Faq.objects.update_or_create(
        slug=SLUG,
        defaults={"question": QUESTION, "answer": ANSWER, "order": min(mx + 1, 18)},
    )


def unseed(apps, schema_editor):
    apps.get_model("ops", "Faq").objects.filter(slug=SLUG).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0079_faq_hide_duplicate_entries"),
    ]
    operations = [migrations.RunPython(seed, unseed)]
