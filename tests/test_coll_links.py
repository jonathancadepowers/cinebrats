"""The [[coll:<slug>]] editorial token expands to a live-named link, so renaming a
Collection updates every description that references it."""

import pytest

from ops.templatetags.cb_markdown import coll_links
from tests.factories import CollectionFactory


@pytest.mark.django_db
def test_token_expands_to_live_named_link():
    CollectionFactory(name="Greatest Films of All Time", slug="gfoat")
    out = coll_links("See [[coll:gfoat]] for more.")
    assert (
        out == 'See <a href="/canon/#/c/gfoat">Greatest Films of All Time</a> for more.'
    )


@pytest.mark.django_db
def test_link_text_follows_a_rename():
    c = CollectionFactory(name="Old Name", slug="gfoat")
    assert "Old Name" in coll_links("[[coll:gfoat]]")
    c.name = "New Name"
    c.save(update_fields=["name"])
    out = coll_links("[[coll:gfoat]]")
    assert "New Name" in out and "Old Name" not in out  # slug stable, name live


@pytest.mark.django_db
def test_unknown_slug_falls_back_to_deslugged_words_no_link():
    out = coll_links("[[coll:some-missing-list]]")
    assert out == "Some Missing List"  # no <a>, no raw token


@pytest.mark.django_db
def test_plain_text_is_unchanged():
    assert coll_links("no tokens here") == "no tokens here"
    assert coll_links("") == ""
