"""The member page's tabs are addressed by hash, so a refresh keeps your place.

Switching tabs is client-side, but the thing that makes it survive a reload is
server-rendered: every nav link's ``href`` IS the tab's hash (it used to be a
dead ``#``). The script writes that same hash with ``history.replaceState`` on
click and reads it back on load, so if the markup ever regresses to ``href="#"``
a refresh silently drops the member back on Activity.
"""

import re

import pytest
from django.template.defaultfilters import slugify

from tests.factories import UserFactory

pytestmark = pytest.mark.django_db

# the tabs the view ships, in order (accounts.views -> "home_nav")
TABS = ["Activity", "Film Log", "Taste", "Tracks", "Canon", "Badges"]


def _nav_links(html):
    nav = re.search(r'<nav class="home__nav">(.*?)</nav>', html, re.S)
    assert nav, "the member page should render its tab nav"
    return re.findall(
        r'<a class="home__navlink[^"]*" href="([^"]*)" data-tab="([^"]*)"', nav.group(1)
    )


def test_every_tab_link_points_at_its_own_hash(client):
    user = UserFactory()
    client.force_login(user)
    links = _nav_links(client.get(f"/{user.profile_slug}/").content.decode())

    assert [tab for _, tab in links] == [slugify(t) for t in TABS]
    for href, tab in links:
        assert href == f"#{tab}", f"{tab} must be addressable as #{tab}, not {href!r}"


def test_the_tab_panels_match_the_nav(client):
    """A hash can only restore a tab that has a panel to show."""
    user = UserFactory()
    client.force_login(user)
    html = client.get(f"/{user.profile_slug}/").content.decode()

    panels = set(re.findall(r'<div class="hp-panel" data-panel="([^"]+)"', html))
    assert {tab for _, tab in _nav_links(html)} <= panels


def _toprow(html):
    """The page's own top row — pagetag on the left, controls on the right."""
    m = re.search(r'<div class="prof__toprow">(.*?)</div>\s*\n\s*<h1', html, re.S)
    assert m, "the member page should render its top row"
    return m.group(1)


def test_the_random_picker_is_gone(client):
    """ "Pick something at random" was retired across the site — the member
    page's own picker went with it."""
    user = UserFactory()
    client.force_login(user)
    html = client.get(f"/{user.profile_slug}/").content.decode()

    assert "rndm" not in html
    assert "data-rnd-" not in html
    assert "data-cp-random" not in html
