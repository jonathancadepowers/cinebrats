"""Create a Collection from a manual-List upload JSON, synchronously.

Same code path as the admin "manual List" upload (``ai.pipeline`` — parse →
resolve films against TMDB → create the Collection + memberships → scoring
fan-out), but run inline from the command line instead of the admin UI + a
background thread. Meant for one-off imports on a one-off dyno (no request
timeout, and it never touches the web dyno). Idempotent-ish: re-running creates
a *second* collection (slugs are de-duped), so run once.

Usage:
    python manage.py import_manual_list <path/to/upload.json> [--lens lists] [--dry-run]

The JSON contract is the manual-List upload format:
    {name, short_description, description, films:[{title,year,justification}], sources:[{name,url}]}
"""

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Create a Collection from a manual-List upload JSON (synchronous)."

    def add_arguments(self, parser):
        parser.add_argument("path", help="Path to the manual-List upload JSON file.")
        parser.add_argument(
            "--lens",
            default="lists",
            help="Lens slug to create under (default: lists).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Parse + report counts only; create nothing.",
        )

    def handle(self, *args, **opts):
        from ai import pipeline
        from ai.models import Orchestration
        from catalog.models import Lens

        try:
            with open(opts["path"], encoding="utf-8") as fh:
                raw = fh.read()
        except OSError as exc:
            raise CommandError(f"Could not read {opts['path']}: {exc}") from exc

        try:
            name, synth = pipeline.parse_manual_list_json(raw)
        except ValueError as exc:
            raise CommandError(f"Invalid upload JSON: {exc}") from exc

        try:
            lens = Lens.objects.get(slug=opts["lens"])
        except Lens.DoesNotExist as exc:
            raise CommandError(f"No lens with slug {opts['lens']!r}.") from exc

        n = len(synth["films"])
        self.stdout.write(
            f"Parsed '{name}' — {n} films, {len(synth['sources'])} sources."
        )
        if opts["dry_run"]:
            self.stdout.write(self.style.WARNING("Dry run — nothing created."))
            return

        orch = Orchestration.objects.create(
            kind=Orchestration.Kind.COLLECTION_BUILD,
            lens=lens,
            description=f"{name} (manual import)",
            status=Orchestration.Status.PENDING,
            progress=[
                {"key": k, "label": lbl, "state": "pending", "detail": ""}
                for k, lbl in pipeline.MANUAL_STEPS
            ],
        )
        self.stdout.write(
            f"Resolving {n} films against TMDB and creating the collection…"
        )
        pipeline._resolve_and_create(orch, lens, name, synth)

        orch.refresh_from_db()
        res = orch.result or {}
        resolved = res.get("films", [])
        unresolved = res.get("unresolved", [])
        coll_id = orch.collection_id
        self.stdout.write(
            self.style.SUCCESS(
                f"Status: {orch.get_status_display()} | collection_id={coll_id} | "
                f"resolved={len(resolved)} | unresolved={len(unresolved)}"
            )
        )
        for u in unresolved:
            self.stderr.write(f"  UNRESOLVED: {u.get('title')} ({u.get('year')})")
