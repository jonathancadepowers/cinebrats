"""Single source of truth for per-lens collection-build inputs.

The dynamic build form, its server-side validation, and the pipeline's
placeholder-filling all read from ``LENSES`` — so a lens's inputs live in exactly
one place. Adding or changing a lens's fields is a one-line edit here; the form
and pipeline follow automatically.

Each field maps one form input to the ``{{PLACEHOLDER}}`` the pipeline
substitutes into that lens's prompts:
  key         form field name and the values-dict key (the field keyed "name" is
              always the Collection's name)
  label       UI label
  widget      "text" | "textarea" | "number"
  required
  placeholder the token replaced in this lens's prompts. Omit it for the shared
              "instructions" field, which fills the universal
              ``{{OPTIONAL_INSTRUCTIONS}}`` slot (present in every curation prompt).
"""

LENSES = {
    "movements": {
        "family": "movement",
        "fields": [
            {
                "key": "name",
                "label": "Collection's Name",
                "widget": "text",
                "required": True,
                "placeholder": "{{COLLECTION_NAME}}",
            },
            {
                "key": "definition",
                "label": "Description",
                "widget": "textarea",
                "required": True,
                "placeholder": "{{COLLECTION_DEFINITION}}",
            },
        ],
    },
    "auteurs": {
        "family": "auteurs",
        "fields": [
            {
                "key": "name",
                "label": "Director's Name",
                "widget": "text",
                "required": True,
                "placeholder": "{{AUTEUR_NAME}}",
            },
            {
                "key": "instructions",
                "label": "Optional Instructions",
                "widget": "textarea",
                "required": False,
            },
        ],
    },
    "lists": {
        "family": "lists",
        "fields": [
            {
                "key": "name",
                "label": "Name",
                "widget": "text",
                "required": True,
                "placeholder": "{{LIST_NAME}}",
            },
            {
                "key": "film_count",
                "label": "Target Size",
                "widget": "number",
                "required": True,
                "placeholder": "{{FILM_COUNT}}",
                "default": "25",
            },
            {
                "key": "definition",
                "label": "Definition",
                "widget": "textarea",
                "required": True,
                "placeholder": "{{LIST_DEFINITION}}",
            },
            {
                "key": "sources",
                "label": "Sources",
                "widget": "textarea",
                "required": True,
                "placeholder": "{{LIST_SOURCES}}",
            },
        ],
    },
}
