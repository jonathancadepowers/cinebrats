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
class TestSignInLinksByDay:
    def test_issued_and_used_per_day_for_two_weeks(self, staff_client):
        from datetime import timedelta

        from django.utils import timezone

        from accounts.models import MagicLinkToken

        for i in range(3):
            MagicLinkToken.issue(f"bot{i}@example.com")
        _t, raw = MagicLinkToken.issue("person@example.com")
        MagicLinkToken.consume(raw)
        old, _ = MagicLinkToken.issue("old@example.com")
        MagicLinkToken.objects.filter(pk=old.pk).update(
            created_at=timezone.now() - timedelta(days=20)
        )

        r = staff_client.get(reverse("siteadmin:users_list"))
        days = r.context["magic_links"]
        assert len(days) == 14
        today = days[0]
        assert today["day"] == timezone.now().date()
        assert (today["issued"], today["used"]) == (4, 1)
        assert sum(d["issued"] for d in days) == 4  # the 20-day-old link is outside
        assert "Sign-in links" in r.content.decode()
