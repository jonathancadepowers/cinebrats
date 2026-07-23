"""The prune_orphan_films command: the canon-integrity repair + the deploy gate
(--check exits non-zero when any film belongs to no collection)."""

from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from catalog.models import Film
from tests.factories import CollectionFilmFactory, FilmFactory


def _orphan():
    # a film created with no membership is an orphan
    return FilmFactory()


@pytest.mark.django_db
class TestPruneOrphansCommand:
    def test_default_prunes_orphans_keeps_members(self):
        member = CollectionFilmFactory().film
        orphan = _orphan()
        call_command("prune_orphan_films", stdout=StringIO())
        assert not Film.objects.filter(pk=orphan.pk).exists()
        assert Film.objects.filter(pk=member.pk).exists()

    def test_dry_run_changes_nothing(self):
        orphan = _orphan()
        out = StringIO()
        call_command("prune_orphan_films", "--dry-run", stdout=out)
        assert Film.objects.filter(pk=orphan.pk).exists()  # untouched
        assert "Would prune" in out.getvalue()

    def test_check_exits_nonzero_when_orphans_exist(self):
        _orphan()
        with pytest.raises(CommandError):
            call_command("prune_orphan_films", "--check", stdout=StringIO())
        # --check must not delete anything
        assert Film.objects.count() == 1

    def test_check_is_clean_when_no_orphans(self):
        CollectionFilmFactory()  # a member, not an orphan
        out = StringIO()
        call_command("prune_orphan_films", "--check", stdout=out)  # no raise
        assert "clean" in out.getvalue().lower()
