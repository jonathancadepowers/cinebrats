"""The privacy entry says the site now counts visits itself, with one cookie
holding a random id. Edits the stored answer in place, sentence by sentence,
starting from the text prod carries (an answer is editable in /admin, so the
database is the authority on it): a sentence that is not there is left alone,
so nothing an editor wrote is reverted. Umami is still named, since it runs
alongside until it is removed."""

from django.db import migrations

PRIVACY = "what-data-does-cinebrats-collect-and-how-is-it-han"

ANALYTICS_OLD = (
    "- **Anonymous analytics.** We use [Umami](https://umami.is/), a "
    "privacy-first, cookieless analytics tool, to count page views and see which "
    "features get used. It doesn't track you across other sites and doesn't "
    "build an advertising profile."
)
ANALYTICS_NEW = (
    "- **Anonymous analytics.** We count page views and see which features get "
    "used ourselves, with one cookie of our own that holds a random number and "
    "nothing about you — not your name, your email or your address. It's kept "
    "for a year and never shared. For now we also use [Umami](https://umami.is/), "
    "a privacy-first, cookieless analytics tool, for the same counts. Neither "
    "tracks you across other sites or builds an advertising profile."
)

COOKIES_OLD = (
    "We use a cookie to keep you signed in, and a second one to remember that "
    "this device belongs to a member, so a returning visitor lands somewhere "
    "sensible. You can switch that second one off under Settings → Nit Picky "
    "Stuff. We don't use advertising or tracking cookies — which is why you "
    "won't see a cookie-consent banner."
)
COOKIES_NEW = (
    "We use a cookie to keep you signed in, and a second one to remember that "
    "this device belongs to a member, so a returning visitor lands somewhere "
    "sensible. You can switch that second one off under Settings → Nit Picky "
    "Stuff. A third holds the random number we count visits by, kept for a year. "
    "All three are our own; we don't use advertising cookies or anyone else's "
    "tracking cookies — which is why you won't see a cookie-consent banner."
)

DATE_OLD = "*Last updated: October 2026.*"
DATE_NEW = "*Last updated: November 2026.*"

EDITS = ((ANALYTICS_OLD, ANALYTICS_NEW), (COOKIES_OLD, COOKIES_NEW), (DATE_OLD, DATE_NEW))


def _apply(answer, pairs):
    for old, new in pairs:
        answer = answer.replace(old, new)
    return answer


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for faq in Faq.objects.filter(slug=PRIVACY):
        faq.answer = _apply(faq.answer, EDITS)
        faq.save(update_fields=["answer"])


def backward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for faq in Faq.objects.filter(slug=PRIVACY):
        faq.answer = _apply(faq.answer, [(n, o) for o, n in EDITS])
        faq.save(update_fields=["answer"])


class Migration(migrations.Migration):
    dependencies = [("ops", "0081_faq_refresh_import_privacy_dates")]

    operations = [migrations.RunPython(forward, backward)]
