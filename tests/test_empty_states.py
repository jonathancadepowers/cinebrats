"""Empty states: what a signed-in member with NO data sees, and whether it
points them at the thing that would fill the section.

A brand-new account is the first impression of the product, so every member-only
section that can be empty has to say what goes there and link to where it is
made. These are regression tests for sections that previously rendered blank (or
rendered a dead-end line with nowhere to go).
"""

import pytest
from django.test import override_settings

from tests.factories import (
    CollectionFilmFactory,
    FilmFactory,
    UserFactory,
    UserFilmFactory,
)


@pytest.mark.django_db
class TestMemberPageEmptyStates:
    """The member's own page at /<slug>/ with nothing logged, answered or set."""

    def _page(self, client, user):
        return client.get(f"/{user.profile_slug}/").content.decode()

    def test_film_log_tab_is_not_blank(self, member, member_client):
        """Both boxes in the Film Log tab are membership-gated; with no films the
        panel used to render completely empty."""
        body = self._page(member_client, member)
        assert "Nothing logged yet." in body
        assert 'class="cb-empty"' in body
        # and it offers both ways to get films in
        assert "Open the Logger" in body
        assert "Import from Letterboxd" in body

    def test_activity_tab_stubs_link_somewhere(self, member, member_client):
        body = self._page(member_client, member)
        assert "No films logged yet." in body
        assert "No collections completed yet." in body
        assert 'href="/logger/"' in body
        assert "Set a goal" in body

    def test_taste_tab_nudges_each_empty_section(self, member, member_client):
        body = self._page(member_client, member)
        assert "Answer the taste questions" in body
        assert "#taste-subbox" in body
        assert "Build my Top 10" in body
        assert "#top-ten-subbox" in body
        assert "Add a moment" in body
        assert "#moments-subbox" in body

    def test_empty_top_ten_shows_ten_slots(self, member, member_client):
        """The shape of what's missing is visible — ten dashed ranks, not a void."""
        body = self._page(member_client, member)
        assert body.count('class="toprow toprow--empty"') == 10

    def test_badges_tab_points_at_the_canon(self, member, member_client):
        body = self._page(member_client, member)
        assert "No badges yet." in body
        assert "Find a collection to finish" in body

    def test_summary_badge_is_absent_until_one_is_earned(self, member, member_client):
        """A master plate certifying "expert in 0 collections" is worse than none."""
        body = self._page(member_client, member)
        assert 'class="badgecard"' not in body

    def test_timeline_section_renders_when_nothing_scored(self, member, member_client):
        """The section used to disappear entirely rather than explain itself."""
        body = self._page(member_client, member)
        assert "Scoring Timeline" in body
        assert "Nothing has moved your score yet." in body

    def test_about_me_nudges_a_wholly_blank_profile_once(self, member, member_client):
        """The box is a fixed slab — several blanks collapse to ONE task line."""
        body = self._page(member_client, member)
        assert "Finish your profile" in body
        assert body.count('class="about__empty"') == 1

    def test_about_me_names_the_one_missing_piece(self, member, member_client):
        """Bio and details filled, links not — the nudge asks for the links."""
        member.bio = "Watches everything twice."
        member.country = "US"
        member.save()
        body = self._page(member_client, member)
        assert "Link your Letterboxd, IMDb or site" in body
        assert "Finish your profile" not in body

    def test_share_is_hidden_until_something_is_logged(self, member, member_client):
        """Sharing an empty profile sells nothing."""
        assert 'class="prof-share__btn"' not in self._page(member_client, member)
        film = FilmFactory()
        CollectionFilmFactory(film=film)
        UserFilmFactory(user=member, film=film)
        assert 'class="prof-share__btn"' in self._page(member_client, member)

    def test_a_visitor_sees_no_owner_tasks(self, member_client):
        """The nudges are chores for the owner — a visitor gets the plain line."""
        other = UserFactory(profile_slug="someone-else", profile_private=False)
        body = member_client.get(f"/{other.profile_slug}/").content.decode()
        assert "Set up your bio" not in body
        assert "Open the Logger" not in body
        assert "No films logged yet." in body

    def test_filled_sections_show_no_nudge(self, member, member_client):
        film = FilmFactory()
        CollectionFilmFactory(film=film)
        UserFilmFactory(user=member, film=film)
        body = self._page(member_client, member)
        assert "Nothing logged yet." not in body
        # (the timeline nudge is keyed to the ledger, which the factory bypasses,
        # so it legitimately still shows here — covered by its own test above)


@pytest.mark.django_db
class TestOtherEmptyStates:
    def test_canon_browse_explains_zero_numbers(self, member_client):
        film = FilmFactory()
        CollectionFilmFactory(film=film)
        body = member_client.get("/canon/browse/").content.decode()
        assert "Your numbers are all zero" in body
        assert "Open the Logger" in body

    def test_canon_browse_drops_the_nudge_once_logged(self, member, member_client):
        film = FilmFactory()
        CollectionFilmFactory(film=film)
        UserFilmFactory(user=member, film=film)
        body = member_client.get("/canon/browse/").content.decode()
        assert "Your numbers are all zero" not in body

    def test_goals_box_offers_a_first_goal(self, member_client):
        film = FilmFactory()
        CollectionFilmFactory(film=film)
        body = member_client.get("/canon/browse/").content.decode()
        assert "Recommend my first goal" in body

    @override_settings(SHOW_COMMUNITY_FEATURES=True)
    def test_settings_tracking_groups_each_say_their_own_thing(self, member_client):
        """One generic line repeated down the card tells a member nothing, so each
        group carries its own empty copy and its own destination."""
        body = member_client.get("/settings/").content.decode()
        assert "You have not started a campaign yet." in body
        assert "No votes cast yet." in body
        assert "No editorial votes yet." in body
        assert "No tracks yet." in body
        assert "Vote in this month" in body

    def test_dead_member_home_route_is_gone(self, member_client):
        """/home/ rendered a logged-in page with no content at all."""
        assert member_client.get("/home/").status_code == 404


@pytest.mark.django_db
class TestCommunityFeatureFlag:
    """Campaigns and the monthly editorial poll are built but not exposed yet.
    settings.SHOW_COMMUNITY_FEATURES hides every front-end surface; nothing about
    the models, endpoints, jobs or /admin console changes."""

    def test_community_page_hides_campaigns_and_voting(self, member_client):
        body = member_client.get("/community/").content.decode()
        assert 'id="campaigns"' not in body
        assert 'id="editorial"' not in body
        # the parts of the page that ARE exposed still render
        assert "Leaderboard" in body or "lb__" in body

    @override_settings(SHOW_COMMUNITY_FEATURES=True)
    def test_community_page_shows_them_when_enabled(self, member_client):
        body = member_client.get("/community/").content.decode()
        assert 'id="campaigns"' in body
        assert 'id="editorial"' in body

    def test_campaign_toasts_are_not_polled(self, member_client):
        """The site-wide notification poll rides with the feature."""
        body = member_client.get("/settings/").content.decode()
        assert "/campaigns/notifications/" not in body

    @override_settings(SHOW_COMMUNITY_FEATURES=True)
    def test_campaign_toasts_return_when_enabled(self, member_client):
        body = member_client.get("/settings/").content.decode()
        assert "/campaigns/notifications/" in body

    def test_campaign_endpoints_still_work(self, member_client):
        """Hidden on the front end only — the backend is untouched."""
        r = member_client.get(
            "/campaigns/notifications/", HTTP_X_REQUESTED_WITH="XMLHttpRequest"
        )
        assert r.status_code == 200
