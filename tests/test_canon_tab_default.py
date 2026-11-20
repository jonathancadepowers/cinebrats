"""The member page's Canon tab opens on Movements: that box is picked and its
table is showing on first load, and every other box waits to be chosen."""

import re

import pytest

from catalog.models import Lens
from tests.factories import CollectionFactory, CollectionFilmFactory, UserFactory


@pytest.fixture
def member():
    for slug in ("movements", "auteurs", "lists"):
        CollectionFilmFactory(
            collection=CollectionFactory(lens=Lens.objects.get(slug=slug))
        )
    return UserFactory()


def _page(client, user):
    return client.get(f"/{user.profile_slug}/").content.decode()


def _tag(body, pattern):
    return re.search(pattern, body, re.S).group(0)


@pytest.mark.django_db
class TestTheCanonTabOpensOnMovements:
    def test_the_movements_box_is_picked(self, client, member):
        client.force_login(member)
        box = _tag(_page(client, member), r'<button[^>]*data-lensbox="movements"[^>]*>')
        assert "is-on" in box
        assert 'aria-selected="true"' in box

    def test_the_movements_table_is_showing(self, client, member):
        client.force_login(member)
        panel = _tag(
            _page(client, member), r'<div[^>]*data-lenspanel="movements"[^>]*>'
        )
        assert " hidden" not in panel

    def test_the_other_boxes_wait(self, client, member):
        client.force_login(member)
        body = _page(client, member)
        for slug in ("auteurs", "lists"):
            box = _tag(body, rf'<button[^>]*data-lensbox="{slug}"[^>]*>')
            assert "is-on" not in box and 'aria-selected="false"' in box
            panel = _tag(body, rf'<div[^>]*data-lenspanel="{slug}"[^>]*>')
            assert " hidden" in panel

    def test_a_visitor_gets_it_too(self, client, member):
        box = _tag(_page(client, member), r'<button[^>]*data-lensbox="movements"[^>]*>')
        assert "is-on" in box
