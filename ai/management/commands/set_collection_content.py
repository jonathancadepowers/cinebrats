"""Update an existing Collection's description and per-film justifications from a
JSON file, matching films by TMDB id. Field-only updates (uses queryset .update(),
so no Collection.save() side-effects — slug/mosaic are untouched) and no scoring
impact (description/justification don't affect scores).

JSON shape:
    {
      "collection_id": 364,
      "description": "<p>…</p>",              # optional
      "short_description": "…",               # optional
      "justifications": {"<tmdb_id>": "text", …}
    }

Usage:
    python manage.py set_collection_content <path.json> [--dry-run]
"""

import json

from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = (
        "Update a Collection's description + per-film justifications from a JSON file."
    )

    def add_arguments(self, parser):
        parser.add_argument("path", help="Path to the content JSON file.")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would change; write nothing.",
        )

    def handle(self, *args, **opts):
        from catalog.models import Collection, CollectionFilm

        try:
            with open(opts["path"], encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            raise CommandError(f"Could not read/parse {opts['path']}: {exc}") from exc

        cid = data.get("collection_id")
        try:
            coll = Collection.objects.get(pk=cid)
        except Collection.DoesNotExist as exc:
            raise CommandError(f"No collection with id {cid!r}.") from exc

        just = data.get("justifications") or {}
        dry = opts["dry_run"]

        updated, nomatch = 0, []
        for cf in CollectionFilm.objects.filter(collection=coll).select_related("film"):
            key = str(cf.film.tmdb_id)
            text = just.get(key)
            if text is None:
                nomatch.append(f"{cf.film.title} (tmdb {cf.film.tmdb_id})")
                continue
            if not dry:
                CollectionFilm.objects.filter(pk=cf.pk).update(justification=text)
            updated += 1

        coll_fields = {}
        if data.get("description") is not None:
            coll_fields["description"] = data["description"]
        if data.get("short_description") is not None:
            coll_fields["short_description"] = data["short_description"]
        if coll_fields and not dry:
            Collection.objects.filter(pk=coll.pk).update(**coll_fields)

        self.stdout.write(
            self.style.SUCCESS(
                f"{'DRY-RUN: ' if dry else ''}Collection {cid} — "
                f"{updated} justifications updated, "
                f"description={'yes' if 'description' in coll_fields else 'no'}, "
                f"short_description={'yes' if 'short_description' in coll_fields else 'no'}, "
                f"films without a justification match: {len(nomatch)}."
            )
        )
        for t in nomatch:
            self.stderr.write(f"  no match: {t}")
