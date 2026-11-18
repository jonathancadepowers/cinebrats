"""Rewrite The Briefing's instructions in the ``watch_guide`` prompt.

The first wording listed kinds of context and let the model pick any five. This
one starts from the viewer: the five things most likely to confuse someone
today, or stop them appreciating the film, because they do not know its world —
and it names BOTH worlds, the one the story is set in and the one the film was
made in (the old text only named the latter, which for a period film is the
wrong one).

The prompt is editable in ``/admin → Prompts``, so this replaces only the old
Briefing block where it still stands, word for word. A body an editor has
already reworded is left exactly as it is.
"""

from django.db import migrations

OLD = """THE BRIEFING — the cultural, political and cinematic context this film assumes \
its audience already has. Read right before watching.
- Each point is something the film's first audience walked in knowing and \
today's viewer may not: the moment in history, the politics of the country and \
year it was made in, the genre or movement it belongs to or reacts against, \
what its director and stars meant to audiences at the time, the conventions it \
plays with.
- Do not summarise the plot. Say what is useful to KNOW, not what happens."""

NEW = """THE BRIEFING — the cultural, political and cinematic context this film assumes \
its audience already has. Read right before watching.
- Think about the five things most likely to confuse a modern-day viewer who \
is not familiar with this film's time period, culture or politics. These are \
the five most common reasons someone today would fail to appreciate it, simply \
because they do not understand the world in which the film exists.
- That world is both the one the story is set in and the one the film was made \
in. Draw on whichever matters: the history and politics on screen, the country \
and year of production, the genre or movement the film belongs to or reacts \
against, what its director and stars meant to audiences then, the conventions \
it plays with.
- Each point gives the viewer the knowledge that removes the confusion. Do not \
summarise the plot, and do not explain story events: say what is useful to \
KNOW going in, not what happens."""


def _swap(apps, old, new):
    Prompt = apps.get_model("ai", "Prompt")
    prompt = Prompt.objects.filter(name="watch_guide").first()
    if prompt is None:
        return "no watch_guide prompt"
    if old not in prompt.body:
        return "left as it is (the Briefing block has been reworded by hand)"
    prompt.body = prompt.body.replace(old, new)
    prompt.save(update_fields=["body"])
    return "Briefing instructions replaced"


def forwards(apps, schema_editor):
    # Said in the release log: the prompt is editable, so whether this changed
    # anything in a given environment is worth being able to read off.
    print(f" watch_guide prompt: {_swap(apps, OLD, NEW)}", end="")


def backwards(apps, schema_editor):
    _swap(apps, NEW, OLD)


class Migration(migrations.Migration):
    dependencies = [("ai", "0024_seed_watch_guide_prompt")]

    operations = [migrations.RunPython(forwards, backwards)]
