"""Backfill permalink slugs for existing FAQs, then add the stub
'Can I suggest new Collections be added?' entry (the anchor the Community
Editorial Voting panel links to, and where voting-result updates will live)."""

from django.db import migrations
from django.utils.text import slugify

SUGGEST_SLUG = "suggest-new-collections"
SUGGEST_QUESTION = "Can I suggest new Collections be added?"
SUGGEST_ANSWER = (
    "Yes — and your voice steers the canon. On the **Community** page you'll find "
    "**Editorial Voting**: a rotating slate of candidate Collections across Lists, "
    "Movements, and Auteurs. You get **one vote per week** (Monday to Sunday, UTC); "
    "cast it for the Collection you most want to see, and you can revoke and re-cast "
    "it any time before the week turns over.\n\n"
    "Don't see the one you're dreaming of? Use **Nominate your own** on that same "
    "panel to send us a freeform pitch — there's no limit on suggestions.\n\n"
    "_This is also where we'll post recent voting results and note which Collections "
    "are on the way. Check back after each week closes._"
)


def _unique(model, base, used):
    base = (base or "faq")[:56]
    slug, i = base, 2
    while slug in used or model.objects.filter(slug=slug).exists():
        slug = f"{base[:52]}-{i}"
        i += 1
    used.add(slug)
    return slug


def forwards(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    used = set()
    for f in Faq.objects.all():
        if not f.slug:
            f.slug = _unique(Faq, slugify(f.question)[:50], used)
            f.save(update_fields=["slug"])
    if not Faq.objects.filter(slug=SUGGEST_SLUG).exists():
        top = Faq.objects.order_by("-order").first()
        Faq.objects.create(
            question=SUGGEST_QUESTION,
            answer=SUGGEST_ANSWER,
            slug=SUGGEST_SLUG,
            order=(top.order + 1) if top else 0,
        )


def backwards(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.filter(slug=SUGGEST_SLUG).delete()


class Migration(migrations.Migration):
    dependencies = [("ops", "0062_faq_slug")]
    operations = [migrations.RunPython(forwards, backwards)]
