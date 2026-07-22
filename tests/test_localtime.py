"""Timestamps render as <time data-localtime> + a shared localizer script, so the
browser rewrites them to the viewer's timezone (DB stays UTC)."""

import pytest
from django.urls import reverse

from ai.models import Orchestration

SELECTOR = "time[data-localtime]"  # the query the shared localizer JS runs


@pytest.mark.django_db
def test_localizer_script_included_on_end_user_pages(member_client):
    # Settings extends base.html (unlike the standalone marketing home page).
    resp = member_client.get(reverse("account_settings"))
    assert resp.status_code == 200
    assert SELECTOR in resp.content.decode()  # partial is wired into base.html


@pytest.mark.django_db
def test_admin_timestamp_is_localizable(staff_client):
    # An exchanges row renders Orchestration.created_at.
    Orchestration.objects.create(description="x")
    resp = staff_client.get(reverse("siteadmin:exchanges_list"))
    assert resp.status_code == 200
    body = resp.content.decode()
    assert SELECTOR in body  # localizer script wired into siteadmin/base.html
    assert 'data-localtime="date"' in body  # the created_at cell is a <time> element
    # The machine-readable value is ISO-8601 UTC (Django |date:'c' → +00:00 offset).
    assert "+00:00" in body
