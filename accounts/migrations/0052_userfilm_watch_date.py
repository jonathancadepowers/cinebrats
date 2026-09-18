"""Separate "when you logged it" from "when you watched it".

``created_at`` was doing two jobs: for a film logged in the app it meant "when
you told us", but the Letterboxd importer overwrote it with the diary date, so
for an imported film it meant "when you watched it" — the same column, two
meanings, with nothing on the row to say which.

It splits here:

* ``log_date``   — a rename of ``created_at``. Always when the member told us,
  which is when the score moved. The Scoring Timeline and collection completion
  dates read this.
* ``watch_date`` — new, nullable. The calendar day they actually saw the film.

``backdated`` is dropped: a backdated film is now simply one with no watch date.
The backfill honours it — a flagged row becomes NULL (we never knew when), and
an unflagged row takes the day it was logged, which is the best available guess
and exactly what the old diary already assumed.
"""

from django.db import migrations, models


def backfill_watch_dates(apps, schema_editor):
    UserFilm = apps.get_model("accounts", "UserFilm")
    # Flagged rows genuinely have no known watch date → leave watch_date NULL.
    # Everything else was shown in the diary at its logged date, so keep that
    # reading: the day it was logged is the day it was (assumed) watched.
    UserFilm.objects.filter(backdated=False).update(watch_date=models.F("log_date"))


def unbackfill(apps, schema_editor):
    """Rebuild the flag from the data before the column goes away."""
    UserFilm = apps.get_model("accounts", "UserFilm")
    UserFilm.objects.update(backdated=models.Q(watch_date__isnull=True))


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0051_pending_letterboxd_import"),
    ]

    operations = [
        migrations.RenameField(
            model_name="userfilm", old_name="created_at", new_name="log_date"
        ),
        migrations.AddField(
            model_name="userfilm",
            name="watch_date",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.RunPython(backfill_watch_dates, unbackfill),
        migrations.RemoveField(model_name="userfilm", name="backdated"),
    ]
