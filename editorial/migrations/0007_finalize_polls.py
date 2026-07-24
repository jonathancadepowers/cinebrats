"""Finalize the poll switch: make Vote.poll required, move the one-vote-per-type
uniqueness onto the poll, and drop the now-unused Nomination.status (votability is
poll membership). Runs after the backfill (0006) has filled every Vote.poll.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("editorial", "0006_backfill_polls")]

    operations = [
        migrations.RemoveConstraint(
            model_name="vote",
            name="uniq_editorial_vote_per_month",
        ),
        migrations.AlterField(
            model_name="vote",
            name="poll",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="votes",
                to="editorial.poll",
            ),
        ),
        migrations.AddConstraint(
            model_name="vote",
            constraint=models.UniqueConstraint(
                fields=["user", "type", "poll"],
                name="uniq_editorial_vote_per_poll",
            ),
        ),
        migrations.RemoveField(
            model_name="nomination",
            name="status",
        ),
    ]
