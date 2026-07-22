from django.db import migrations

# "The more Collections it belongs to, the more it's worth" overstates it: an
# Auteur membership adds to a Film's centrality but nothing to its per-film value
# (Auteurs pay out only on Collection completion). Tighten both centrality lines
# so they don't imply centrality maps straight to score.

REPLACEMENTS = [
    (
        "is its *centrality* — the more it has, the more it's worth to your Cinephilia Score.",
        "is its *centrality*. Those memberships are what feed your Cinephilia Score — "
        "though not all of them count equally toward it.",
    ),
    (
        "That overlap is a Film's *centrality* — the more Collections it belongs to, "
        "the more it's worth to your Cinephilia Score.",
        "That overlap is a Film's *centrality* — how many Collections it appears in. "
        "Those memberships feed your Cinephilia Score, though not all count equally toward it.",
    ),
]


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for f in Faq.objects.all():
        new = f.answer
        for old, repl in REPLACEMENTS:
            new = new.replace(old, repl)
        if new != f.answer:
            f.answer = new
            f.save(update_fields=["answer"])


def backward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for f in Faq.objects.all():
        new = f.answer
        for old, repl in REPLACEMENTS:
            new = new.replace(repl, old)
        if new != f.answer:
            f.answer = new
            f.save(update_fields=["answer"])


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0053_faq_remove_honorable_mentions"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
