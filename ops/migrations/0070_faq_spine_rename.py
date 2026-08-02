from django.db import migrations

_FAQ_SLUG = "what-is-a-cinephilia-score-and-how-is-it-calculate"

# The spine link becomes a live-name token so its text auto-follows any future
# rename; the Chinatown worked-example stays plain italic, hardcoded to the name.
_OLD_LINK = "[Greatest Films of All Time](https://cinebrats.com/c/the-greatest-films-of-all-time/)"
_NEW_LINK = "[[coll:the-greatest-films-of-all-time]]"
_OLD_ITALIC = "*Greatest Films of All Time* spine List"
_NEW_ITALIC = "*Greatest 250 Films of All Time* spine List"


def _swap(apps, pairs):
    Faq = apps.get_model("ops", "Faq")
    for f in Faq.objects.filter(slug=_FAQ_SLUG):
        a = f.answer or ""
        for old, new in pairs:
            a = a.replace(old, new)
        if a != f.answer:
            f.answer = a
            f.save(update_fields=["answer"])


def forward(apps, schema_editor):
    _swap(apps, [(_OLD_LINK, _NEW_LINK), (_OLD_ITALIC, _NEW_ITALIC)])


def backward(apps, schema_editor):
    _swap(apps, [(_NEW_LINK, _OLD_LINK), (_NEW_ITALIC, _OLD_ITALIC)])


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0069_seed_admin_email"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
