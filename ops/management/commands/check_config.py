"""Config-completeness gate — flag DB-backed configuration this environment is
missing, so a value set up in one environment (dev) but forgotten in another
(prod) is caught instead of silently absent.

Walks ``ops.config_manifest`` (the single source of "what an environment needs")
and reports each requirement's status, grouped by category.

Modes:
  (default)   print the full report; exit 0.
  --check     print the report; exit NON-ZERO only if a SEEDED requirement is
              missing (a migration didn't land — a real problem everywhere). ENV
              config (per-environment secrets like LLM keys) is reported but never
              fails the gate, since it's legitimately absent in dev/CI/fresh prod.

Run against prod in the deploy pipeline:
  heroku run --no-tty -a cinebrats -- python manage.py check_config --check
"""

from itertools import groupby

from django.core.management.base import BaseCommand, CommandError

from ops.config_manifest import SEEDED, evaluate, seeded_missing


class Command(BaseCommand):
    help = (
        "Report DB-backed config this environment is missing (settings, prompts, "
        "LLM keys, reasons, scoring weights, profile questions, guide). --check "
        "exits non-zero if any seeded item is missing (a migration didn't land)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--check",
            action="store_true",
            help="Exit non-zero if any seeded requirement is missing.",
        )

    def handle(self, *args, **options):
        rows = evaluate()
        missing_seeded = seeded_missing(rows)
        missing_env = [r for r in rows if not r["ok"] and r["kind"] != SEEDED]

        rows_sorted = sorted(rows, key=lambda r: r["category"])
        for category, group in groupby(rows_sorted, key=lambda r: r["category"]):
            group = list(group)
            self.stdout.write(f"\n{category}")
            for r in group:
                mark = "✓" if r["ok"] else "✗"
                tag = "" if r["ok"] else f"  → {r['detail'] or 'missing'}; {r['hint']}"
                self.stdout.write(f"  {mark} {r['label']} [{r['kind']}]{tag}")

        ok = sum(1 for r in rows if r["ok"])
        self.stdout.write(
            f"\n{ok}/{len(rows)} present · {len(missing_seeded)} seeded missing · "
            f"{len(missing_env)} env not set."
        )

        if options["check"] and missing_seeded:
            names = ", ".join(f"{r['category']}:{r['label']}" for r in missing_seeded)
            raise CommandError(
                f"{len(missing_seeded)} seeded config item(s) missing in this "
                f"environment: {names}. A migration didn't land — run `migrate` / "
                "investigate the seed."
            )
