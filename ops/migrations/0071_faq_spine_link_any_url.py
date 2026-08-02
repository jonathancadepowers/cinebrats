import re

from django.db import migrations

_FAQ_SLUG = "what-is-a-cinephilia-score-and-how-is-it-calculate"
_SPINE_REF = "[[coll:the-greatest-films-of-all-time]]"

# Any markdown link whose target points at the spine collection (via either the
# /c/<slug>/ or the older /canon/#<slug> form) — regardless of the link text —
# becomes the live-name token, so the text auto-follows future renames. This
# converges prod (which was hand-edited to a /canon/# anchor) with dev; 0070 only
# caught the exact /c/ string. Idempotent: once tokenized, nothing matches.
_LINK_RE = re.compile(
    r"\[[^\]]*\]\(https?://[^)]*the-greatest-films-of-all-time[^)]*\)"
)


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for f in Faq.objects.filter(slug=_FAQ_SLUG):
        new = _LINK_RE.sub(_SPINE_REF, f.answer or "")
        if new != f.answer:
            f.answer = new
            f.save(update_fields=["answer"])


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0070_faq_spine_rename"),
    ]

    operations = [
        migrations.RunPython(forward, migrations.RunPython.noop),
    ]
