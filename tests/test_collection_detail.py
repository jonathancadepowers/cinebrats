"""The /c/<slug>/ collection page shows the full editorial description above the
films — first paragraph by default, the rest behind a Show more/less toggle —
falling back to the short description when there's no full one."""

from datetime import date

import pytest

from tests.factories import CollectionFactory, CollectionFilmFactory, LensFactory


def _collection(description, short="A short blurb."):
    lens = LensFactory(slug="movements", name="Movements")
    col = CollectionFactory(
        lens=lens,
        name="Test Movement",
        description=description,
        short_description=short,
    )
    CollectionFilmFactory(collection=col, film__release_date=date(1960, 1, 1))
    return col


@pytest.mark.django_db
class TestCollectionDetailDescription:
    # Assert on the markup (class="…") not the bare class name, which also
    # appears in the page's CSS.
    FULL_BLOCK = '<div class="cdesc__body prose">'
    TOGGLE_BTN = '<button type="button" class="cdesc__toggle"'

    def test_full_description_with_toggle_when_multi_paragraph(self, member_client):
        col = _collection("First para.\n\nSecond para.\n\nThird para.")
        body = member_client.get(f"/c/{col.slug}/").content.decode()
        assert self.FULL_BLOCK in body  # the full-description block renders
        assert "First para." in body
        assert "Second para." in body  # the whole body is present (behind the toggle)
        assert self.TOGGLE_BTN in body  # toggle shown because there's >1 paragraph

    def test_no_toggle_for_single_paragraph(self, member_client):
        col = _collection("Only one paragraph here.")
        body = member_client.get(f"/c/{col.slug}/").content.decode()
        assert self.FULL_BLOCK in body
        assert "Only one paragraph here." in body
        assert self.TOGGLE_BTN not in body  # nothing to expand → no toggle

    def test_falls_back_to_short_when_no_full_description(self, member_client):
        col = _collection("", short="Just the short blurb.")
        body = member_client.get(f"/c/{col.slug}/").content.decode()
        assert self.FULL_BLOCK not in body  # no full-description block
        assert "Just the short blurb." in body  # short description shown instead
