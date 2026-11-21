"""The privacy and account-deletion entries say what the analytics app actually
keeps: once a member signs in, their page views and feature use are tied to
their account (pre-sign-up visits on that browser included), and deleting the
account deletes them. Also: the name Google or Apple sends is discarded, never
stored.

Edits the stored answers in place, sentence by sentence, from the text prod
carries; a sentence that is not there is left alone, so nothing an editor wrote
is reverted."""

from django.db import migrations

PRIVACY = "what-data-does-cinebrats-collect-and-how-is-it-han"
DELETION = "how-do-i-delete-my-account-and-my-data"

PRIVACY_EDITS = (
    (
        "we receive your name and email address from them.",
        "we receive your email address from them. They send your name too; we "
        "throw it away, because on CineBrats you're known by your username alone.",
    ),
    (
        "- **Anonymous analytics.** We count page views and see which features get "
        "used ourselves, with one cookie of our own that holds a random number and "
        "nothing about you — not your name, your email or your address. It's kept "
        "for a year and never shared. It doesn't track you across other sites or "
        "build an advertising profile.",
        "- **Site usage.** We count page views and which features get used "
        "ourselves, with one cookie of our own that holds a random number. While "
        "you're signed out it tells us nothing about who you are. Once you sign in, "
        "the pages you visit and the features you use are tied to your account — "
        "including what you did on that browser before you made one — so we can "
        "see how people find CineBrats and what they do here. We also keep the site "
        "you came from, the page you landed on, your country and whether you were "
        "on a phone, but not your IP address: only a scrambled code standing in for "
        "your network, which we use to spot bots. All of it is deleted after 13 "
        "months, and none of it is shared. We don't track you across other sites or "
        "build an advertising profile.",
    ),
    (
        "and understand in aggregate what's working.",
        "and understand what's working: how people find the site, where the "
        "sign-up steps lose them, and whether members come back.",
    ),
    (
        "A third holds the random number we count visits by, kept for a year.",
        "A third holds the random number we count visits by, kept for a year; once "
        "you sign in, it's tied to your account.",
    ),
)

DELETION_EDITS = (
    (
        "Deleting your account erases your personal data from the CineBrats "
        "production database (though we can’t guarantee the data will be deleted "
        "from our secure backups). Anonymous, aggregate analytics that can't be "
        "traced back to you may also remain.",
        "Deleting your account erases your personal data from the CineBrats "
        "production database, including the record of the pages you visited and the "
        "features you used (though we can’t guarantee the data will be deleted from "
        "our secure backups).",
    ),
    # The wording seeded by 0061, still in a database prod's edit never reached.
    (
        "Deleting your account erases your personal data from CineBrats. "
        "Anonymous, aggregate analytics that can't be traced back to you may "
        "remain, since they contain nothing that identifies you.",
        "Deleting your account erases your personal data from CineBrats, including "
        "the record of the pages you visited and the features you used.",
    ),
)


def _apply(answer, pairs):
    for old, new in pairs:
        answer = answer.replace(old, new)
    return answer


def _edit(apps, slug, pairs):
    Faq = apps.get_model("ops", "Faq")
    for faq in Faq.objects.filter(slug=slug):
        faq.answer = _apply(faq.answer, pairs)
        faq.save(update_fields=["answer"])


def forward(apps, schema_editor):
    _edit(apps, PRIVACY, PRIVACY_EDITS)
    _edit(apps, DELETION, DELETION_EDITS)


def backward(apps, schema_editor):
    _edit(apps, PRIVACY, [(n, o) for o, n in PRIVACY_EDITS])
    _edit(apps, DELETION, [(n, o) for o, n in DELETION_EDITS])


class Migration(migrations.Migration):
    dependencies = [("ops", "0083_retire_umami")]

    operations = [migrations.RunPython(forward, backward)]
