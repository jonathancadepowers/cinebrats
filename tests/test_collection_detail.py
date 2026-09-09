"""A collection's drill-in body shows the full editorial description above the
films — first paragraph by default, the rest behind a Show more/less toggle —
falling back to the short description when there's no full one.

There is no standalone /c/<slug>/ page anymore, so this exercises the same
fragment endpoint both drill-ins (/canon/ and /canon/browse/) actually use.
"""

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
        body = member_client.get(f"/c/{col.slug}/fragment/").json()["html"]
        assert self.FULL_BLOCK in body  # the full-description block renders
        assert "First para." in body
        assert "Second para." in body  # the whole body is present (behind the toggle)
        assert self.TOGGLE_BTN in body  # toggle shown because there's >1 paragraph

    def test_no_toggle_for_single_paragraph(self, member_client):
        col = _collection("Only one paragraph here.")
        body = member_client.get(f"/c/{col.slug}/fragment/").json()["html"]
        assert self.FULL_BLOCK in body
        assert "Only one paragraph here." in body
        assert self.TOGGLE_BTN not in body  # nothing to expand → no toggle

    def test_falls_back_to_short_when_no_full_description(self, member_client):
        col = _collection("", short="Just the short blurb.")
        body = member_client.get(f"/c/{col.slug}/fragment/").json()["html"]
        assert self.FULL_BLOCK not in body  # no full-description block
        assert "Just the short blurb." in body  # short description shown instead


@pytest.mark.django_db
class TestSources:
    """A List's citation apparatus — what the list is built from — rendered as
    its own box right after the description, only for Lists that have any."""

    def _list_collection(self, sources):
        lens = LensFactory(slug="lists", name="Lists")
        col = CollectionFactory(
            lens=lens,
            name="Test List",
            description="A list.",
            sources=sources,
        )
        CollectionFilmFactory(collection=col, film__release_date=date(1960, 1, 1))
        return col

    def test_a_list_with_sources_gets_the_box(self, member_client):
        col = self._list_collection(
            [
                {"name": "Sight & Sound Poll", "url": "https://example.com/ss"},
                {"name": "No-URL Source"},
            ]
        )
        body = member_client.get(f"/c/{col.slug}/fragment/").json()["html"]
        assert '<div class="csrc">' in body
        assert '<p class="csrc__head">Sources</p>' in body
        assert '<a class="csrc__link" href="https://example.com/ss"' in body
        assert "Sight &amp; Sound Poll" in body or "Sight & Sound Poll" in body
        assert "No-URL Source" in body  # a source with no url still lists its name

    def test_a_list_with_no_sources_gets_no_box(self, member_client):
        col = self._list_collection([])
        body = member_client.get(f"/c/{col.slug}/fragment/").json()["html"]
        assert '<div class="csrc">' not in body

    def test_sources_always_sit_behind_a_show_more_toggle(self, member_client):
        # The collection's one-paragraph description alone wouldn't earn a
        # toggle — but the Sources box needs one to hide behind, so it must
        # render anyway.
        col = self._list_collection([{"name": "Sight & Sound Poll"}])
        body = member_client.get(f"/c/{col.slug}/fragment/").json()["html"]
        assert 'class="coll__films-desc cdesc"' in body
        assert '<span class="cdesc__toggle__txt">Show more</span>' in body

    def test_a_movement_never_gets_the_box_even_with_sources_set(self, member_client):
        """Sources are a List concept; is_list gates the box regardless of
        whether the field happens to hold data on a non-List collection."""
        lens = LensFactory(slug="movements", name="Movements")
        col = CollectionFactory(
            lens=lens,
            name="Test Movement",
            sources=[{"name": "Should not show", "url": "https://example.com"}],
        )
        CollectionFilmFactory(collection=col, film__release_date=date(1960, 1, 1))
        body = member_client.get(f"/c/{col.slug}/fragment/").json()["html"]
        assert '<div class="csrc">' not in body
