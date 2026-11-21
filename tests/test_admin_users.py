"""The siteadmin Users table columns: it shows Films Logged, Goals Set, and
Onboarding State (and no longer the Name / Roles columns)."""

import pytest
from django.urls import reverse

from tests.factories import (
    CollectionFactory,
    FilmFactory,
    GoalFactory,
    UserFactory,
    UserFilmFactory,
)


@pytest.mark.django_db
class TestAdminUsersColumns:
    def test_headers_added_and_removed(self, staff_client):
        body = staff_client.get(reverse("siteadmin:users_list")).content.decode()
        # new columns present
        assert "Films Logged" in body
        assert "Goals Set" in body
        assert "Onboarding State" in body
        # removed columns gone
        assert "<th>Name</th>" not in body
        assert "<th>Roles</th>" not in body

    def test_counts_are_correct(self, staff_client):
        u = UserFactory()
        u.onboarding_state = 3
        u.save(update_fields=["onboarding_state"])
        UserFilmFactory(user=u, film=FilmFactory())
        UserFilmFactory(user=u, film=FilmFactory())
        GoalFactory(user=u, collection=CollectionFactory(), slot=1)

        r = staff_client.get(reverse("siteadmin:users_list"))
        assert r.status_code == 200
        row = {x.email: x for x in r.context["users"]}[u.email]
        assert row.films_logged == 2  # counts don't double from the two joins
        assert row.goals_set == 1
        assert row.onboarding_state == 3


@pytest.mark.django_db
class TestTheTable:
    def test_it_opens_on_last_seen_newest_first(self, staff_client, staff):
        from datetime import timedelta

        from django.utils import timezone

        from tests.factories import UserFactory

        now = timezone.now()
        old = UserFactory(email="old@x.test", last_seen_at=now - timedelta(days=3))
        new = UserFactory(email="new@x.test", last_seen_at=now - timedelta(hours=1))
        never = UserFactory(email="never@x.test", last_seen_at=None)
        type(staff).objects.filter(pk=staff.pk).update(last_seen_at=None)
        body = staff_client.get(reverse("siteadmin:users_list")).content.decode()
        order = [body.index(u.email) for u in (new, old, never)]
        assert order == sorted(order)
        assert (
            'data-sort="num" aria-sort="descending"><button type="button" class="us-sort">Last seen'
            in body
        )

    def test_every_data_column_sorts_and_actions_share_one_row(self, staff_client):
        body = staff_client.get(reverse("siteadmin:users_list")).content.decode()
        assert body.count('class="us-sort"') == 10
        assert "data-user-actions" in body and "flex-nowrap" in body

    def test_the_sign_in_links_row_is_gone(self, staff_client):
        body = staff_client.get(reverse("siteadmin:users_list")).content.decode()
        assert "Sign-in links, last 14 days" not in body
