"""The admin's Notifications page opens on the unreviewed alerts."""

import pytest
from django.urls import reverse

from ops.models import InfraNotification


@pytest.mark.django_db
class TestTheDefaultFilter:
    def _make(self):
        InfraNotification.objects.create(title="Fresh alert", message="m", source="x")
        InfraNotification.objects.create(
            title="Old alert",
            message="m",
            source="x",
            status=InfraNotification.Status.REVIEWED,
        )

    def test_it_opens_on_unreviewed(self, staff_client):
        self._make()
        body = staff_client.get(
            reverse("siteadmin:infra_notifications")
        ).content.decode()
        assert "Fresh alert" in body and "Old alert" not in body
        assert 'href="?status=new" class="btn btn-primary"' in body

    def test_all_is_still_a_choice(self, staff_client):
        self._make()
        body = staff_client.get(
            reverse("siteadmin:infra_notifications"), {"status": "all"}
        ).content.decode()
        assert "Fresh alert" in body and "Old alert" in body
