"""Guide moved from the navbar to a fixed ? button (bottom-right); a new
Community link takes its navbar slot."""

import pytest
from django.urls import reverse


@pytest.mark.django_db
class TestNavAndGuideFab:
    def test_navbar_swaps_guide_for_community(self, member_client):
        body = member_client.get(reverse("canon")).content.decode()
        # Community is now in the navbar, linking to its page
        assert 'href="/community/"' in body
        assert "Community" in body
        # the fixed Guide (?) button is present and points at the guide
        assert 'class="guidefab"' in body
        assert 'href="/guide/"' in body

    def test_guide_fab_hidden_on_guide_and_home(self, member_client):
        # no self-link on the guide itself
        guide = member_client.get(reverse("guide")).content.decode()
        assert 'class="guidefab"' not in guide
        # and hidden on the member home page (an explicit exclusion)
        home = member_client.get(reverse("member_home")).content.decode()
        assert 'class="guidefab"' not in home

    def test_community_page_renders(self, member_client):
        resp = member_client.get(reverse("community"))
        assert resp.status_code == 200
        assert "Community" in resp.content.decode()
