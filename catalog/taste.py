"""Shared option sets for the taste questions (the /logger2 onboarding trio, also
editable on /settings). Kept in one place so the pairing modal, the settings form,
and any future AI feature agree on the vocabulary."""

from django.db.models import Min

# Q1 — "Do you like non-English films?"
FOREIGN_CHOICES = ["Love them", "Some", "Prefer English"]

# Q3 — "Select all of the Collection types you're interested in" (multi-select)
COLLECTION_TYPES = [
    "All-time greatest Lists",
    "Important film Movements",
    "Works of Essential Directors",
]


def decade_labels():
    """Q2 — the "oldest decade you're up for" slider options: the actual oldest
    decade in the canon up through the 1990s (newest selectable). Returns
    ``(labels, default_index)`` where the default is the 1930s when present."""
    from catalog.models import Film

    oldest = Film.objects.filter(
        orphaned_via_campaign=False, release_date__isnull=False
    ).aggregate(m=Min("release_date"))["m"]
    oldest_decade = (oldest.year // 10 * 10) if oldest else 1920
    decades = list(range(oldest_decade, 2000, 10))  # …1990 inclusive
    labels = [f"{d}s" for d in decades]
    default_idx = decades.index(1930) if 1930 in decades else 0
    return labels, default_idx
