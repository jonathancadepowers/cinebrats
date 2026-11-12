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


def _lost_its_collection():
    """A film that was in a collection and no longer is — the real orphan."""
    membership = CollectionFilmFactory()
    film = membership.film
    membership.delete()
    return film


@pytest.mark.django_db
class TestOrphanCheckCommand:
    def test_nothing_is_ever_deleted(self):
        member = CollectionFilmFactory().film
        orphan = _lost_its_collection()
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
        orphan = _lost_its_collection()
        with pytest.raises(CommandError):
            call_command("prune_orphan_films", "--check", stdout=StringIO())
        assert Film.objects.filter(pk=orphan.pk).exists()  # still not deleted

    def test_check_clean_when_no_orphans(self):
        CollectionFilmFactory()  # a member, not an orphan
        out = StringIO()
        call_command("prune_orphan_films", "--check", stdout=out)  # no raise
        assert "clean" in out.getvalue().lower()


@pytest.mark.django_db
class TestOnlyAFilmThatWasInTheCanonCanBeOrphaned:
    """Members search for, log and add to Tracks any film they like. None of
    those was ever in a collection, so none can have LOST its place in one — on
    prod the alert was firing on 4,386 of them."""

    def _check(self):
        out = StringIO()
        call_command("prune_orphan_films", "--check", stdout=out)
        return out.getvalue().lower()

    def test_a_film_that_was_never_in_a_collection_is_not_an_orphan(self):
        FilmFactory()  # e.g. opened from search and never logged
        assert "clean" in self._check()

    def test_nor_is_one_a_member_logged(self):
        from tests.factories import UserFilmFactory

        UserFilmFactory(film=FilmFactory())
        assert "clean" in self._check()

    def test_joining_a_collection_is_remembered(self):
        film = CollectionFilmFactory().film
        film.refresh_from_db()
        assert film.ever_in_canon is True
        assert "clean" in self._check()

    def test_a_log_does_not_excuse_a_film_that_lost_its_collection(self):
        from scoring.mutations import unflagged_orphan_film_ids
        from tests.factories import UserFilmFactory

        orphan = _lost_its_collection()
        UserFilmFactory(film=orphan)
        UserFilmFactory(film=orphan)
        assert [pk for pk, _ in unflagged_orphan_film_ids()] == [orphan.pk]
