from django.db import migrations

# The honorable-mention concept was removed from the product entirely (schema +
# code + data, catalog migration 0029): every collection_films row is now a real
# membership that counts toward centrality, Collection size, and completion. The
# Cinephilia Score FAQ still carried a paragraph describing honorable mentions as
# excluded — no longer true, and describing something that doesn't exist. Drop it.

OLD = (
    "\n\n**Honorable mentions are excluded from all of it.** A film flagged as an "
    "honorable mention adds nothing to its own value, nothing to a Collection's "
    "size or completion, and earns you nothing for having seen it."
)


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for f in Faq.objects.all():
        if OLD in f.answer:
            f.answer = f.answer.replace(OLD, "")
            f.save(update_fields=["answer"])


def backward(apps, schema_editor):
    # Honorable mentions are gone for good; don't reintroduce the paragraph.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0052_remove_setting_description"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
