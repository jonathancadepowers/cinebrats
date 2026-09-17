"""Retire the duplicate Guide entries.

"Who created CineBrats?" and "What new features does CineBrats plan to add?"
each existed TWICE on the live Guide: ops/0072 and ops/0073 seeded new rows
rather than updating the originals, and nothing hid the originals. Each pair is
resolved to the answer that was kept — the personal origin story for the first,
the short beta-roadmap answer for the second — by hiding the other. Hiding, not
deleting, so the retired copy is still in /admin if it is ever wanted back.
"""

from django.db import migrations

# slug → hidden
STATES = {
    # "Who created CineBrats?" — keep the personal one (stub- slug, the original)
    "stub-who-created-cinebrats": False,
    "who-created-cinebrats": True,
    # "What new features…" — keep the short beta-roadmap one
    "what-new-features-does-cinebrats-plan-to-add": False,
    "stub-what-new-features-does-cinebrats-plan-to-add": True,
}


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for slug, hidden in STATES.items():
        Faq.objects.filter(slug=slug).update(hidden=hidden)


def backward(apps, schema_editor):
    # Before this, every one of the four was visible.
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.filter(slug__in=STATES).update(hidden=False)


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0078_faq_contact_address"),
    ]
    operations = [migrations.RunPython(forward, backward)]
