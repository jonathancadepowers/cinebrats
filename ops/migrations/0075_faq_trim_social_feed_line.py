from django.db import migrations

QUESTION = "What is CineBrats? Who's it for?"
OLD = (
    " It isn't a social feed or a watch diary; other services "
    "(like [Letterboxd](https://letterboxd.com/)) already do that well. "
    "It's a narrower, more deliberate thing."
)


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    faq = Faq.objects.filter(question=QUESTION).first()
    if faq and OLD in faq.answer:
        faq.answer = faq.answer.replace(OLD, "")
        faq.save(update_fields=["answer"])


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0074_faq_canon_only_scoring"),
    ]

    operations = [
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
