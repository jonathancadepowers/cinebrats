"""Recalibrate an existing database onto canon-only scoring (``base_z = 0``).

The premise of the site is that a film earns you points because it belongs to
one or more Collections — so a film in none is worth nothing. Fresh databases
get that from the field defaults; a database created before the change still
carries a ``base_z = 1.0`` weights version, and weights rows are immutable, so
moving it over means inserting a NEW version. The same version also introduces
the Auteur membership weight, so that every film in the canon — including one
whose only home is an Auteur collection — is worth something.

Goes through ``scoring.mutations.apply_weights``, which inserts the version,
recalibrates every user's cached score and appends one ``weights_changed``
ledger event — so the ledger stays reconcilable against the live score
(``reconcile_ledger`` afterwards should report no drift).

Idempotent: a no-op once the current version already scores canon-only.
"""

from django.core.management.base import BaseCommand

from scoring import mutations
from scoring.models import ScoringWeightsVersion

# The canon-only formula: no per-film base, and every Lens carries weight so
# that belonging to ANY collection is worth something.
_TARGET = {"base_z": 0.0, "auteur_weight": 0.15}
_NOTE = "Canon-only scoring: only films in a collection earn points."


class Command(BaseCommand):
    help = "Insert a base_z=0 weights version and recalibrate every user (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would change without writing anything.",
        )

    def handle(self, *args, **options):
        current = ScoringWeightsVersion.current()
        if all(getattr(current, k) == v for k, v in _TARGET.items()):
            self.stdout.write(
                self.style.SUCCESS("Already canon-only (base_z=0) — nothing to do.")
            )
            return

        fields = [
            f.name
            for f in ScoringWeightsVersion._meta.get_fields()
            if getattr(f, "concrete", False)
            and f.name
            not in ("id", "effective_at", "created_at", "activated_by", "note")
        ]
        weights = {name: getattr(current, name) for name in fields}
        weights.update(_TARGET)
        weights["note"] = _NOTE

        if options["dry_run"]:
            changes = ", ".join(
                f"{k} {getattr(current, k)} -> {v}"
                for k, v in _TARGET.items()
                if getattr(current, k) != v
            )
            self.stdout.write(
                f"Would insert a new version ({changes}) and recalibrate every user."
            )
            return

        event = mutations.apply_weights(weights)
        touched = event.items.count()
        self.stdout.write(
            self.style.SUCCESS(
                f"Canon-only weights applied ({_TARGET}); "
                f"recalibrated {touched} user(s)."
            )
        )
