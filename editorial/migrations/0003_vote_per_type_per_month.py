"""Switch voting from one-per-week to one-per-Lens-type-per-calendar-month.

Replaces Vote.week_start (+ its unique constraint) with a denormalized ``type``
FK and ``month_start``, uniquely constrained on (user, type, month_start). The
old weekly votes are cleared first — semantics changed, and the feature isn't
live yet, so there's nothing worth migrating (prod's Vote table is empty)."""

import django.db.models.deletion
from django.db import migrations, models


def clear_votes(apps, schema_editor):
    apps.get_model("editorial", "Vote").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [
        ("catalog", "0001_initial"),
        ("editorial", "0002_nomination_url"),
    ]

    operations = [
        migrations.RunPython(clear_votes, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="vote", name="uniq_editorial_vote_per_week"
        ),
        migrations.RemoveField(model_name="vote", name="week_start"),
        migrations.AddField(
            model_name="vote",
            name="type",
            field=models.ForeignKey(
                default=None,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="+",
                to="catalog.lens",
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="vote",
            name="month_start",
            field=models.DateField(db_index=True, default=None),
            preserve_default=False,
        ),
        migrations.AddConstraint(
            model_name="vote",
            constraint=models.UniqueConstraint(
                fields=("user", "type", "month_start"),
                name="uniq_editorial_vote_per_month",
            ),
        ),
    ]
