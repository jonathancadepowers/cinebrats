"""The siteadmin Links page — a curated list of external tools. Umami's dashboard
link went with Umami; the page stays for tools added later."""

import pytest
from django.urls import reverse


@pytest.mark.django_db
class TestAdminLinks:
    def test_nav_has_links_entry(self, staff_client):
        body = staff_client.get(reverse("siteadmin:dashboard")).content.decode()
        assert 'href="/admin/links/"' in body

    def test_umami_is_gone(self, staff_client):
        body = staff_client.get(reverse("siteadmin:links_list")).content.decode()
        assert "umami" not in body.lower()
        assert "No links configured" in body
