"""Umami is gone: the site counts its own visits (the analytics app).

* Deletes the alerts the retired ``notify_new_visitors`` job left in the admin's
  Notifications feed (one per new Umami session, about 11,600 of them), so the
  unreviewed count means something again, and that job's two Settings rows.
* Takes Umami out of the Guide's privacy entry, editing the stored answer in
  place, sentence by sentence, from the text prod carries; a sentence that is
  not there is left alone, so nothing an editor wrote is reverted.
"""

from django.db import migrations

PRIVACY = "what-data-does-cinebrats-collect-and-how-is-it-han"

EDITS = (
    (
        "It's kept for a year and never shared. For now we also use "
        "[Umami](https://umami.is/), a privacy-first, cookieless analytics tool, "
        "for the same counts. Neither tracks you across other sites or builds an "
        "advertising profile.",
        "It's kept for a year and never shared. It doesn't track you across other "
        "sites or build an advertising profile.",
    ),
    (
        "Google and Apple (sign-in), our hosting and CDN providers (delivery and "
        "security), and Umami (analytics).",
        "Google and Apple (sign-in), and our hosting and CDN providers (delivery "
        "and security).",
    ),
)

RETIRED_SETTINGS = ("visitor_notify_after", "visitors_last_viewed_at")


def _apply(answer, pairs):
    for old, new in pairs:
        answer = answer.replace(old, new)
    return answer


def forward(apps, schema_editor):
    apps.get_model("ops", "InfraNotification").objects.filter(
        source="notify_new_visitors"
    ).delete()
    apps.get_model("ops", "Setting").objects.filter(key__in=RETIRED_SETTINGS).delete()
    Faq = apps.get_model("ops", "Faq")
    for faq in Faq.objects.filter(slug=PRIVACY):
        faq.answer = _apply(faq.answer, EDITS)
        faq.save(update_fields=["answer"])


def backward(apps, schema_editor):
    """The alerts are not restored (they described Umami sessions that no
    longer matter); the privacy wording is."""
    Faq = apps.get_model("ops", "Faq")
    for faq in Faq.objects.filter(slug=PRIVACY):
        faq.answer = _apply(faq.answer, [(n, o) for o, n in EDITS])
        faq.save(update_fields=["answer"])


class Migration(migrations.Migration):
    dependencies = [("ops", "0082_faq_privacy_own_analytics")]

    operations = [migrations.RunPython(forward, backward)]
