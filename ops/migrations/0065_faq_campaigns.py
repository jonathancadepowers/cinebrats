"""Add the Guide Q/A explaining how community campaigns work (in the CineBrats
voice). Idempotent by slug; permalinked."""

from django.db import migrations

SLUG = "how-campaigns-work"
QUESTION = "How do campaigns to change a Collection work?"
ANSWER = """A campaign is how you propose a change to a Collection's line-up — add a film, remove one, or swap one for another. It's the community's hand on the canon.

**Starting one.** On any Collection page, hit “Start a campaign.” Pick what you want to do, choose the film (search all of TMDB to add one; pick from the current line-up to remove one), and tell us why from a short list of reasons. Two rules keep it focused: you can run **one campaign at a time**, and a Collection can only have **three** going at once.

**The sanity check.** If you're adding a film, it first gets a quick AI gut-check — does this plausibly belong? Proposing Fight Club for the French New Wave won't fly. Removals skip this and go straight to a vote.

**The vote.** Once it's live, other members vote for it (you can't vote on your own, and it's yes-only — no downvotes). Attach a short comment if you like. A campaign needs **10 votes within three months** to pass. Change your mind? Pull your vote any time while it's open.

**What happens if it passes.** The change applies automatically — the film is added, removed, or replaced — and everyone whose score is affected sees it land on their profile timeline. You and everyone who voted get a notification. If it expires without enough votes, only you (the proposer) hear about it.

**About removed films.** A film voted out of a Collection is retired, not erased — your rating of it is never lost, and if a future campaign brings it back, it's the same film with your rating intact."""


def forwards(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    if Faq.objects.filter(slug=SLUG).exists():
        return
    top = Faq.objects.order_by("-order").first()
    Faq.objects.create(
        question=QUESTION,
        answer=ANSWER,
        slug=SLUG,
        order=(top.order + 1) if top else 0,
    )


def backwards(apps, schema_editor):
    apps.get_model("ops", "Faq").objects.filter(slug=SLUG).delete()


class Migration(migrations.Migration):
    dependencies = [("ops", "0064_infranotification")]

    operations = [migrations.RunPython(forwards, backwards)]
