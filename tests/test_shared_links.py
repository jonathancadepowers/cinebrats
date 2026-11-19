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


class TestTheWayBackToastOnPublicPages:
    """The red toast in the bottom-left corner that a member sees while a
    drill-in is open ("You're viewing a single collection… Want to see
    more?") is on the public film and collection pages too, as a link to the
    canon."""

    RULE = ".cdx-backbar{position:fixed;left:1.4rem;bottom:1.4rem"

    def _collection_page(self):
        link = CollectionFilmFactory()
        return (
            Client()
            .get(reverse("collection_page", args=[link.collection.slug]))
            .content.decode(),
            link,
        )

    def test_a_collection_page_has_it_with_the_collection_wording(self):
        html, _link = self._collection_page()
        toast = re.search(r'<a class="cdx-backbar is-on"[^>]*>(.*?)</a>', html, re.S)
        assert toast
        assert f'href="{reverse("canon")}"' in toast.group(0)
        assert (
            "You&rsquo;re viewing a single collection in the CineBrats canon. Want to see more?"
            in toast.group(1)
        )

    def test_a_film_page_has_it_with_the_watch_guide_wording(self):
        _html, link = self._collection_page()
        html = (
            Client()
            .get(reverse("watch_guide_page", args=[link.film.tmdb_id]))
            .content.decode()
        )
        toast = re.search(
            r'<a class="cdx-backbar is-on is-guide"[^>]*>(.*?)</a>', html, re.S
        )
        assert toast
        assert f'href="{reverse("canon")}"' in toast.group(0)
        assert (
            "You&rsquo;re viewing a single film&rsquo;s <b>Watch Guide</b> from the "
            "CineBrats canon. Want to see more?" in toast.group(1)
        )

    def test_all_three_pages_draw_it_from_one_set_of_styles(self):
        # One definition, included wherever the toast appears: the member
        # page's drill-in and the two public pages cannot drift apart.
        collection, link = self._collection_page()
        film = (
            Client()
            .get(reverse("watch_guide_page", args=[link.film.tmdb_id]))
            .content.decode()
        )
        member = UserFactory()
        mine = _page(viewer=member, owner=member)
        for html in (collection, film, mine):
            assert html.count(self.RULE) == 1

    def test_the_member_pages_own_toast_is_still_a_button_that_closes_the_drill_in(
        self,
    ):
        member = UserFactory()
        html = _page(viewer=member, owner=member)
        assert '<button type="button" class="cdx-backbar" data-cdx-back' in html
        assert '<a class="cdx-backbar' not in html

    def test_the_page_leaves_room_so_the_toast_never_sits_on_the_join_box(self):
        html, _link = self._collection_page()
        assert html.index('class="cb-join"') < html.index('class="cdx-backbar-room"')
