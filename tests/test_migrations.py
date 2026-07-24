"""Tests for the hand-written data migrations — that they transform data as
claimed, not just that they apply. Uses django-test-migrations to stand up the
"before" state, run the migration, and assert on the "after" state.

These are slower than the rest of the suite (each migrates the schema up/down),
so they carry the ``slow`` marker.
"""

from datetime import date

import pytest
from django.utils import timezone
from django_test_migrations.contrib.unittest_case import MigratorTestCase

pytestmark = pytest.mark.slow


class SeedLensesMigrationTest(MigratorTestCase):
    """catalog/0002 seeds the five canonical Lenses."""

    migrate_from = ("catalog", "0001_initial")
    migrate_to = ("catalog", "0002_seed_lenses")

    def test_five_lenses_seeded_with_locked_slugs(self):
        Lens = self.new_state.apps.get_model("catalog", "Lens")
        slugs = set(Lens.objects.values_list("slug", flat=True))
        assert {"movements", "genres", "periods", "auteurs", "lists"} <= slugs


class DropRetiredLensesMigrationTest(MigratorTestCase):
    """catalog/0034 drops the retired Genres/Periods lenses (0002 still seeds them,
    so a fresh DB — a new worktree — re-inherits them until this runs)."""

    migrate_from = ("catalog", "0033_collection_created_at")
    migrate_to = ("catalog", "0034_drop_retired_lenses")

    def test_genres_and_periods_are_dropped(self):
        Lens = self.new_state.apps.get_model("catalog", "Lens")
        slugs = set(Lens.objects.values_list("slug", flat=True))
        assert "genres" not in slugs and "periods" not in slugs
        # the live taxonomy survives
        assert {"movements", "auteurs", "lists"} <= slugs


class HonorableMentionRemovalMigrationTest(MigratorTestCase):
    """catalog/0029 retires honorable mentions: any film that is NOT a real
    member of at least one Collection is deleted, and the column is dropped."""

    migrate_from = ("catalog", "0028_film_overview")
    migrate_to = ("catalog", "0029_remove_collectionfilm_is_honorable_mention")

    def prepare(self):
        Lens = self.old_state.apps.get_model("catalog", "Lens")
        Collection = self.old_state.apps.get_model("catalog", "Collection")
        Film = self.old_state.apps.get_model("catalog", "Film")
        CollectionFilm = self.old_state.apps.get_model("catalog", "CollectionFilm")

        # Unique name/slug — the seed_lenses migration (0002) has already run by
        # 0028, so the canonical lenses exist; avoid colliding with them.
        lens = Lens.objects.create(
            name="Honorable Test Lens", slug="honorable-test", description="x"
        )
        col = Collection.objects.create(
            lens=lens, name="HM Test", slug="hm-test", description="x"
        )

        def mkfilm(tmdb_id, title):
            return Film.objects.create(
                tmdb_id=tmdb_id,
                title=title,
                release_date=date(1960, 1, 1),
                tmdb_synced_at=timezone.now(),
            )

        real = mkfilm(1, "Real Member")
        honorable = mkfilm(2, "Honorable Only")
        CollectionFilm.objects.create(
            collection=col, film=real, is_honorable_mention=False
        )
        CollectionFilm.objects.create(
            collection=col, film=honorable, is_honorable_mention=True
        )

    def test_honorable_only_film_is_deleted_real_member_survives(self):
        Film = self.new_state.apps.get_model("catalog", "Film")
        titles = set(Film.objects.values_list("title", flat=True))
        assert "Real Member" in titles
        assert "Honorable Only" not in titles

    def test_column_is_gone(self):
        CollectionFilm = self.new_state.apps.get_model("catalog", "CollectionFilm")
        field_names = {f.name for f in CollectionFilm._meta.get_fields()}
        assert "is_honorable_mention" not in field_names


class ProfileSlugBackfillMigrationTest(MigratorTestCase):
    """accounts/0009 mints a profile_slug for every existing user from the local
    part of their email, resolving collisions with a numeric suffix."""

    migrate_from = (
        "accounts",
        "0008_alter_user_managers_remove_user_username_and_more",
    )
    migrate_to = ("accounts", "0009_user_profile_slug")

    def prepare(self):
        User = self.old_state.apps.get_model("accounts", "User")
        # Two users whose local parts collide → the second must get a suffix.
        User.objects.create(email="cinephile@a.com", is_active=True)
        User.objects.create(email="cinephile@b.com", is_active=True)

    def test_slugs_minted_and_unique(self):
        User = self.new_state.apps.get_model("accounts", "User")
        slugs = list(User.objects.order_by("id").values_list("profile_slug", flat=True))
        assert all(slugs)  # every user has a non-empty slug
        assert len(set(slugs)) == len(slugs)  # unique
        assert slugs[0] == "cinephile"
        assert slugs[1] != "cinephile"  # collision resolved with a suffix


class PollBackfillMigrationTest(MigratorTestCase):
    """editorial/0006 wraps free-standing votes/nominations into monthly Polls:
    each vote's month gets a Poll (past ones CLOSED), the voted nomination is
    attached, and Vote.poll is set — with no votes lost."""

    migrate_from = ("editorial", "0004_delete_suggestion")
    migrate_to = ("editorial", "0007_finalize_polls")

    def prepare(self):
        User = self.old_state.apps.get_model("accounts", "User")
        Lens = self.old_state.apps.get_model("catalog", "Lens")
        Nomination = self.old_state.apps.get_model("editorial", "Nomination")
        Vote = self.old_state.apps.get_model("editorial", "Vote")

        u = User.objects.create(
            email="voter@x.com", is_active=True, profile_slug="voter-x"
        )
        lens = Lens.objects.create(
            name="Movements X", slug="movements-x", description="x"
        )
        nom = Nomination.objects.create(
            type=lens, name="Old Nom", short_description="A. B.", status="open"
        )
        Vote.objects.create(
            user=u,
            nomination=nom,
            type=lens,
            month_start=date(2020, 1, 1),  # a clearly-past month
            voted_at=timezone.now(),
        )

    def test_vote_wrapped_into_a_closed_poll_no_loss(self):
        Poll = self.new_state.apps.get_model("editorial", "Poll")
        Vote = self.new_state.apps.get_model("editorial", "Vote")

        jan2020 = Poll.objects.get(month=date(2020, 1, 1))
        assert jan2020.status == "closed"  # a past round
        assert jan2020.nominations.filter(name="Old Nom").exists()

        v = Vote.objects.get()  # the one vote survives, now poll-scoped
        assert v.poll_id == jan2020.id
