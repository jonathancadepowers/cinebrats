"""The privacy entry says what the Letterboxd sync reads: a connected member's
public diary feed, about once a day, and that nothing is written to Letterboxd.

Edits the stored answer in place from the text prod carries; a sentence that
is not there is left alone, so nothing an editor wrote is reverted."""

from django.db import migrations

PRIVACY = "what-data-does-cinebrats-collect-and-how-is-it-han"

EDITS = (
    (
        "We keep what we read; the file itself is discarded once it's been read.\n",
        "We keep what we read; the file itself is discarded once it's been read. "
        "If you connect your Letterboxd username, we read your public diary feed "
        "about once a day to log what you watched; we never write to Letterboxd.\n",
    ),
)


def _apply(answer, pairs):
    for old, new in pairs:
        answer = answer.replace(old, new)
    return answer


def _edit(apps, pairs):
    Faq = apps.get_model("ops", "Faq")
    for faq in Faq.objects.filter(slug=PRIVACY):
        faq.answer = _apply(faq.answer, pairs)
        faq.save(update_fields=["answer"])


def forward(apps, schema_editor):
    _edit(apps, EDITS)


def backward(apps, schema_editor):
    _edit(apps, [(n, o) for o, n in EDITS])


class Migration(migrations.Migration):
    dependencies = [("ops", "0085_faq_letterboxd_sync")]

    operations = [migrations.RunPython(forward, backward)]
