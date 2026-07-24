"""A logged-out visitor of a public profile: gets a sign-up pitch, no member-only
dead links, and no guide FAB (the guide is member-only)."""

import pytest
from django.urls import reverse


@pytest.mark.django_db
class TestAnonymousProfileView:
    def test_anon_sees_signup_pitch_and_no_guide_fab(self, member, client):
        resp = client.get(reverse("profile", args=[member.profile_slug]))
        assert resp.status_code == 200  # public profiles are anon-viewable
        body = resp.content.decode()
        assert "data-signup-cta" in body  # the sign-up pitch toast
        assert "Join free" in body and 'href="/"' in body  # links to the homepage
        assert "data-signup-x" in body  # dismissible
        # the member-only routes get neutralized client-side (script is present)
        assert 'querySelectorAll(\'a[href^="/canon"]' in body
        # ...but the navbar is left untouched (the topbar is skipped)
        assert "if (a.closest('.topbar')) return;" in body
        # the guide FAB (links to member-only /guide/) is hidden for anon
        assert 'class="guidefab"' not in body

    def test_member_viewer_gets_no_signup_pitch(self, member, member_client):
        body = member_client.get(
            reverse("profile", args=[member.profile_slug])
        ).content.decode()
        assert "data-signup-cta" not in body  # members don't get the pitch
