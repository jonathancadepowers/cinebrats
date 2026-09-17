"""The Guide link occupies the navbar slot (replacing Community); the fixed
? guide fab has been removed from every page. The Community page itself still
exists and is directly reachable — it's just no longer linked from the navbar."""

import pytest
from django.urls import reverse


@pytest.mark.django_db
class TestNavAndGuideFab:
    def test_navbar_has_guide_not_community(self, member_client):
        body = member_client.get(reverse("canon")).content.decode()
        # Guide now occupies the navbar slot, linking to the guide page
        assert 'href="/guide/"' in body
        assert 'data-umami-event="nav-guide"' in body
        # Community is no longer in the navbar
        assert 'data-umami-event="nav-community"' not in body
        assert 'href="/community/"' not in body

    def test_guide_fab_removed_everywhere(self, member_client):
        # the fixed ? fab is gone from a normal member page...
        canon = member_client.get(reverse("canon")).content.decode()
        assert 'class="guidefab"' not in canon
        # ...and remains absent on the guide page and member home
        guide = member_client.get(reverse("guide")).content.decode()
        assert 'class="guidefab"' not in guide
        home = member_client.get(reverse("my_profile"), follow=True).content.decode()
        assert 'class="guidefab"' not in home

    def test_community_page_still_reachable(self, member_client):
        # de-linked from the nav, but the page itself is untouched
        resp = member_client.get(reverse("community"))
        assert resp.status_code == 200
        assert "Community" in resp.content.decode()
