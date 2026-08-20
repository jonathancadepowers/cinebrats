"""Teach the manual-List synthesis prompt to emit an optional exact ``tmdb_id``.

Generic titles ("Salesman", "Dreams", "The Class") can't be resolved reliably by
title search alone — TMDB's first hit has repeatedly been the wrong film. The
ingest now honours a per-film ``tmdb_id`` as an exact pin, so the prompt asks for
one whenever the title is ambiguous. Idempotent; a hand-edited prompt that
already mentions tmdb_id is left alone.
"""

from django.db import migrations

OLD_SHAPE = (
    '{"title": "English title", "year": 1960, "justification": "2-4 sentences on '
    'why this film belongs, grounded in the sources"}'
)
NEW_SHAPE = (
    '{"title": "English title", "year": 1960, "tmdb_id": 27375, "justification": '
    '"2-4 sentences on why this film belongs, grounded in the sources"}'
)

OLD_RULE = (
    "- Every film object has exactly three keys: title (string), year (a bare "
    "integer), justification (string)."
)
NEW_RULE = (
    "- Every film object has these keys: title (string), year (a bare integer), "
    "justification (string), and tmdb_id (a bare integer, optional).\n"
    '- "tmdb_id" is the film\'s numeric id on themoviedb.org (the number in a URL '
    "like themoviedb.org/movie/27375). INCLUDE IT whenever the title is short, "
    "generic, or shared with other films — e.g. Salesman, Dreams, The Class, "
    "Solaris — because a title search alone will otherwise match the wrong film. "
    "Only give an id you have actually verified; omit the key if you are unsure."
)


def forward(apps, schema_editor):
    Prompt = apps.get_model("ai", "Prompt")
    for p in Prompt.objects.filter(name="lists_manual_synthesis"):
        if "tmdb_id" in p.body:
            continue
        body = p.body.replace(OLD_SHAPE, NEW_SHAPE).replace(OLD_RULE, NEW_RULE)
        if body != p.body:
            p.body = body
            p.save(update_fields=["body"])


def backward(apps, schema_editor):
    Prompt = apps.get_model("ai", "Prompt")
    for p in Prompt.objects.filter(name="lists_manual_synthesis"):
        body = p.body.replace(NEW_SHAPE, OLD_SHAPE).replace(NEW_RULE, OLD_RULE)
        if body != p.body:
            p.body = body
            p.save(update_fields=["body"])


class Migration(migrations.Migration):
    dependencies = [("ai", "0021_seed_auteur_article_prompt")]

    operations = [migrations.RunPython(forward, backward)]
