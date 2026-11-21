"""A Guide entry for the Letterboxd sync: what it reads, how often, and what
it never does. Placed right after the entry on importing from Letterboxd."""

from django.db import migrations

SLUG = "letterboxd-sync"
QUESTION = "Can CineBrats stay in sync with my Letterboxd?"

ANSWER = """Yes. Connect your Letterboxd username once, on [Settings](/settings/#data-import), and every film you log on Letterboxd after that gets logged here too, with its rating and the day you watched it. It scores exactly as if you'd logged it here yourself.

**What we read.** Your public diary feed on Letterboxd, the one at letterboxd.com/your-name/rss/. It holds your most recent diary entries, and nothing else on Letterboxd is touched.

**How often.** Once a day. The first time you connect, we bring over everything already in that feed.

**What it never does.** Nothing is ever written to Letterboxd. A film you've already logged here only takes the new rating, if there is one; your watch date stays as you set it, nothing is ever unlogged, and your Tracks are left alone.

**A private Letterboxd account has no public feed**, so the sync needs a public one. If your feed stops answering, Settings will say so and the sync stops. Disconnect any time, and the films already brought over stay in your log.

For your whole history, including lists, [import your Letterboxd export](/settings/#data-import) as well. The two work fine together."""


def seed(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    after = Faq.objects.filter(slug="how-do-i-import-my-ratings-from-letterboxd").first()
    order = (after.order + 1) if after else 81
    Faq.objects.update_or_create(
        slug=SLUG,
        defaults={"question": QUESTION, "answer": ANSWER, "order": order},
    )


def unseed(apps, schema_editor):
    apps.get_model("ops", "Faq").objects.filter(slug=SLUG).delete()


class Migration(migrations.Migration):
    dependencies = [("ops", "0084_faq_privacy_usage_tied_to_account")]

    operations = [migrations.RunPython(seed, unseed)]
