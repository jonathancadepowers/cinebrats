"""The siteadmin Links page — a curated list of external tools; for now the
Umami analytics dashboard, built from UMAMI_WEBSITE_ID."""

import pytest
from django.test import override_settings
from django.urls import reverse


@pytest.mark.django_db
class TestAdminLinks:
    def test_nav_has_links_entry(self, staff_client):
        body = staff_client.get(reverse("siteadmin:dashboard")).content.decode()
        assert 'href="/admin/links/"' in body  # the new nav item

    @override_settings(UMAMI_WEBSITE_ID="426cd62c-a1e1-4e2e-b727-edb608369925")
    def test_umami_link_built_from_website_id(self, staff_client):
        body = staff_client.get(reverse("siteadmin:links_list")).content.decode()
        assert "Umami Analytics" in body
        assert (
            "cloud.umami.is/analytics/us/websites/"
            "426cd62c-a1e1-4e2e-b727-edb608369925" in body
        )

    @override_settings(UMAMI_WEBSITE_ID="")
    def test_empty_state_when_unconfigured(self, staff_client):
        body = staff_client.get(reverse("siteadmin:links_list")).content.decode()
        assert "cloud.umami.is" not in body
        assert "No links configured" in body
