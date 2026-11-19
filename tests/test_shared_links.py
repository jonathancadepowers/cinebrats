"""Links that travel: a member can copy the public address of what they are
looking at, a logged-out visitor who lands on a member's drill-in address is
sent to the public page, and the film pop-up's Watch Guide button works for a
visitor with no account."""

import re

import pytest
from django.test import Client
from django.urls import reverse

from tests.factories import CollectionFilmFactory, UserFactory

pytestmark = pytest.mark.django_db


def _page(viewer=None, owner=None):
    owner = owner or UserFactory()
    client = Client()
    if viewer is not None:
        client.force_login(viewer)
    return client.get(f"/{owner.profile_slug}/").content.decode()


class TestCopyLinkInTheDrillIns:
    def test_the_drill_in_toolbar_carries_a_copy_link_control(self):
        owner = UserFactory()
        html = _page(viewer=owner, owner=owner)
        tools = re.search(
            r'<div class="cdxtools" data-cdx-tools>(.*?)</div>', html, re.S
        ).group(1)
        button = re.search(r"<button[^>]*data-cdx-copy[^>]*>", tools).group(0)
        assert 'type="button"' in button
        assert 'aria-label="Copy link"' in button

    def test_a_member_looking_at_someone_elses_page_gets_it_too(self):
        html = _page(viewer=UserFactory(), owner=UserFactory())
        assert "data-cdx-copy" in html

    def test_what_it_copies_is_the_public_address_not_the_drill_in_one(self):
        owner = UserFactory()
        html = _page(viewer=owner, owner=owner)
        # Built from what is open: a film's page or a collection's, on this
        # site, never the /<member>/#/… address of the drill-in itself.
        assert (
            "location.origin + publicPath(openKind, openKind === 'f' ? openGuide : openSlug)"
            in html
        )
        assert (
            "function publicPath(kind, key) { return '/' + kind + '/' + encodeURIComponent(key) + '/'; }"
            in html
        )


class TestALoggedOutVisitorOnADrillInAddress:
    def test_the_page_knows_the_visitor_has_no_account_and_sends_them_on(self):
        html = _page()
        assert "var ANON = true;" in html
        assert (
            "if (ANON) { location[opts.replace ? 'replace' : 'assign'](publicPath(kind, slug)); return; }"
            in html
        )

    def test_a_member_is_never_sent_away_from_their_drill_in(self):
        member = UserFactory()
        html = _page(viewer=member, owner=member)
        assert "var ANON = false;" in html
        assert "var ANON = true;" not in html


class TestTheFilmPopUpsWatchGuideButton:
    def test_a_logged_out_visitor_gets_one_that_leads_to_the_public_page(self):
        CollectionFilmFactory()
        html = Client().get(reverse("canon")).content.decode()
        pill = re.search(r'<a class="act act--guide" id="fm-guide"[^>]*>', html).group(
            0
        )
        assert "data-public" in pill
        assert "data-home" not in pill
        assert "hidden" in pill
        # The pop-up's script builds the address from the film's TMDB id.
        assert "guide.hasAttribute('data-public') ? '/f/' + gid + '/'" in html

    def test_a_member_still_gets_theirs_addressed_to_their_own_page(self):
        member = UserFactory()
        html = _page(viewer=member, owner=member)
        pill = re.search(r'<a class="act act--guide" id="fm-guide"[^>]*>', html).group(
            0
        )
        assert f'data-home="/{member.profile_slug}/"' in pill
        assert "data-public" not in pill

    def test_there_is_exactly_one_such_button_either_way(self):
        member = UserFactory()
        assert _page(viewer=member, owner=member).count('id="fm-guide"') == 1
        assert _page().count('id="fm-guide"') == 1
