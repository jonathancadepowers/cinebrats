"""Does the canon hold only what it should?

Two rules, checked together because both are promises about EVERY canon film:

* **Features only.** No film in a collection may be known to run under
  ``catalog.models.FEATURE_MINUTES``. A short is refused when it is added, so
  one found here got in before its running time was known, or TMDB corrected
  the running time afterwards.
* **Every film has a Watch Guide.** A film with none is one the writer has not
  reached yet, or one the model declined even after looking it up.

Read-only, and safe with no arguments (the ``/admin`` Jobs page runs it that
way): it reports and changes nothing. ``--check`` makes a short or a missing
guide a failure, AFTER the counts are printed — over ``heroku run`` the exit
code is always 0, so read the ``CANON_…=`` lines, never the exit code.

A film whose running time is not known is reported and never fails the check:
missing data is not evidence of a short. ``refresh_tmdb --missing-runtime``
fills those in.
"""

from django.core.management.base import BaseCommand, CommandError

from ai import watch_guide
from catalog.models import FEATURE_MINUTES

_SHOWN = 50  # names listed per problem; the counts are always complete


class Command(BaseCommand):
    help = (
        "Report canon films that are shorts or have no Watch Guide. Read-only; "
        "--check exits non-zero if there are any."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--check",
            action="store_true",
            help="Exit non-zero if the canon holds a short or a film with no "
            "Watch Guide.",
        )

    def handle(self, *args, **opts):
        canon = watch_guide.canon_films()
        shorts = list(
            canon.filter(runtime__gt=0, runtime__lt=FEATURE_MINUTES)
            .order_by("title", "pk")
            .values_list("tmdb_id", "title", "runtime")
        )
        unknown = canon.filter(runtime__isnull=True).count()
        set_aside = set(watch_guide.films_set_aside(canon).values_list("pk", flat=True))
        no_guide = list(
            watch_guide.films_without_guides(canon)
            .order_by("title", "pk")
            .values_list("pk", "tmdb_id", "title")
        )

        self.stdout.write(f"CANON_FILMS={canon.count()}")
        self.stdout.write(f"CANON_SHORTS={len(shorts)}")
        self.stdout.write(f"CANON_NO_GUIDE={len(no_guide)}")
        self.stdout.write(f"CANON_RUNTIME_UNKNOWN={unknown}")

        for tmdb_id, title, minutes in shorts[:_SHOWN]:
            self.stdout.write(f"  short     {tmdb_id}  {title} ({minutes} min)")
        for pk, tmdb_id, title in no_guide[:_SHOWN]:
            why = " (the model declined it)" if pk in set_aside else ""
            self.stdout.write(f"  no guide  {tmdb_id}  {title}{why}")
        if unknown:
            self.stdout.write(
                f"{unknown} canon film(s) have no running time on record — run "
                "refresh_tmdb --missing-runtime."
            )

        if not shorts and not no_guide:
            self.stdout.write(
                self.style.SUCCESS(
                    "The canon is features only and every film has a Watch Guide."
                )
            )
            return
        problems = []
        if shorts:
            problems.append(
                f"{len(shorts)} short film(s) in the canon (remove each from "
                "its collections)"
            )
        if no_guide:
            problems.append(f"{len(no_guide)} canon film(s) with no Watch Guide")
        message = "; ".join(problems) + "."
        if opts["check"]:
            raise CommandError(message)
        self.stdout.write(self.style.WARNING(message))
