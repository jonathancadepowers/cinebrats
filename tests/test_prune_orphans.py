"""The orphan-film integrity check (``prune_orphan_films`` command) + deploy gate.

New semantics (docs/campaigns-plan.md §8): films are **never deleted**. A film in
zero collections flagged ``orphaned_via_campaign`` is a normal, expected state
(kept, excluded from the canon). An *unflagged* orphan is an integrity alert —
``--check`` exits non-zero when any exists. Nothing is ever mutated.
"""

from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from catalog.models import Film
from tests.factories import CollectionFilmFactory, FilmFactory


@pytest.mark.django_db
class TestOrphanCheckCommand:
    def test_nothing_is_ever_deleted(self):
        member = CollectionFilmFactory().film
        orphan = FilmFactory()  # unflagged orphan
        call_command("prune_orphan_films", stdout=StringIO())
        # Default mode reports but deletes nothing.
        assert Film.objects.filter(pk=orphan.pk).exists()
        assert Film.objects.filter(pk=member.pk).exists()

    def test_flagged_orphan_is_clean(self):
        # A campaign-orphaned film (kept + flagged) is NOT an alert.
        FilmFactory(orphaned_via_campaign=True)
        CollectionFilmFactory()  # plus a normal member
        out = StringIO()
        call_command("prune_orphan_films", "--check", stdout=out)  # no raise
        assert "clean" in out.getvalue().lower()

    def test_check_flags_unflagged_orphan(self):
        orphan = FilmFactory()  # unflagged orphan
        with pytest.raises(CommandError):
            call_command("prune_orphan_films", "--check", stdout=StringIO())
        assert Film.objects.filter(pk=orphan.pk).exists()  # still not deleted

    def test_check_clean_when_no_orphans(self):
        CollectionFilmFactory()  # a member, not an orphan
        out = StringIO()
        call_command("prune_orphan_films", "--check", stdout=out)  # no raise
        assert "clean" in out.getvalue().lower()
