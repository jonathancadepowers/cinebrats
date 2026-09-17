"""The collection badge plate (``catalog.badge``).

The art is generated, stored on the row, and re-minted whenever membership
changes — so the parts that can silently go wrong are the ones that depend on
the collection's own shape: how many films fit, whether the foot collides with
the film list, and whether the member's name is substituted. These lock that in.
"""

import pytest

from catalog import badge
from tests.factories import CollectionFactory, CollectionFilmFactory, FilmFactory


def _plate(collection, titles):
    return badge.generate_badge(collection, titles, len(titles))


@pytest.mark.django_db
class TestFilmList:
    def test_prints_up_to_the_cap_without_a_more_line(self):
        titles = [f"Film {i}" for i in range(badge.MAX_FILMS)]
        svg = _plate(CollectionFactory(), titles)
        assert "MORE" not in svg
        assert "FILM 1 /" in svg.upper()

    def test_summarizes_the_remainder_past_the_cap(self):
        titles = [f"Film {i}" for i in range(badge.MAX_FILMS + 40)]
        svg = _plate(CollectionFactory(), titles)
        assert f"AND {40} MORE" in svg

    def test_a_long_title_trims_the_list_to_fit_rather_than_overflowing(self):
        """A three-line collection name leaves less room, so fewer films print —
        the list must never run past the foot rule."""
        long_name = CollectionFactory(
            name="The Greatest And Most Essential Films Of All Time Ever Assembled"
        )
        titles = [
            f"A Considerably Longer Film Title Number {i}"
            for i in range(badge.MAX_FILMS)
        ]
        svg = _plate(long_name, titles)
        assert "MORE" in svg  # it trimmed
        assert _last_body_baseline(svg) < _foot_rule_y(svg)

    def test_every_real_collection_fits_inside_its_plate(self):
        """The guard that matters: no collection's film list collides with the foot."""
        col = CollectionFactory()
        films = [CollectionFilmFactory(collection=col).film for _ in range(6)]
        badge.mint(col)
        svg = col.badge_svg
        assert _last_body_baseline(svg) < _foot_rule_y(svg)
        assert films[0].title.upper()[:12] in svg.upper()


def _last_body_baseline(svg):
    import re

    ys = [
        int(y) for y in re.findall(r'<text x="\d+" y="(\d+)"[^>]*font-size="15.5"', svg)
    ]
    return max(ys) if ys else 0


def _foot_rule_y(svg):
    import re

    # the foot rule is the last full-width rect before the tally lines
    ys = [
        int(y)
        for y in re.findall(r'<rect x="\d+" y="(\d+)" width="\d+" height="3"', svg)
    ]
    return max(ys) if ys else 10**6


@pytest.mark.django_db
class TestPlateChrome:
    def test_films_count_and_profile_url_share_one_row(self):
        """They sit on the same baseline, directly under the rule."""
        import re

        svg = _plate(CollectionFactory(), ["One", "Two"])
        foot = re.search(r'<text x="\d+" y="(\d+)"[^>]*>FILMS', svg)
        url = re.search(r'<text x="\d+" y="(\d+)"[^>]*text-anchor="end"', svg)
        assert foot and url
        assert foot.group(1) == url.group(1)

    def test_the_certificate_line_has_no_legalese(self):
        svg = _plate(CollectionFactory(), ["One"])
        assert "HEREBY" not in svg
        assert "THIS CERTIFICATE ASSERTS THAT" in svg

    def test_type_is_one_rich_black_on_every_plate(self):
        """Each plate used to ink its type in a shade of its own field, which read
        as faded on the darker stocks."""
        assert len({p["ink"] for p in badge.PALETTE}) == 1
        assert badge.PLATE_INK == "#0b0b0a"

    def test_the_member_name_is_substituted_per_viewer(self):
        col = CollectionFactory()
        badge.mint(col)
        assert badge.MEMBER_PLACEHOLDER in col.badge_svg  # stored art is generic
        rendered = badge.render(col, "Ada Lovelace", "cinebrats.com/ada")
        assert "ADA LOVELACE" in rendered
        assert "CINEBRATS.COM/ADA" in rendered
        assert badge.MEMBER_PLACEHOLDER not in rendered

    def test_a_name_with_markup_is_escaped(self):
        """The plate upper-cases the name before escaping it, so the entities come
        out upper-cased too — what matters is that no live tag survives."""
        col = CollectionFactory()
        badge.mint(col)
        rendered = badge.render(col, "<script>x</script>", "")
        assert "<script" not in rendered.lower()
        assert "&lt;SCRIPT&gt;" in rendered


@pytest.mark.django_db
def test_membership_changes_remint_the_plate():
    """The plate prints the film list, so it has to follow the membership — the
    re-mint hangs off the scoring service layer (the single editorial write path),
    NOT off a raw CollectionFilm insert, so exercise it through that."""
    from scoring import mutations

    col = CollectionFactory()
    mutations.add_membership(col, FilmFactory(title="Solaris"))
    col.refresh_from_db()
    assert "SOLARIS" in col.badge_svg.upper()

    mutations.add_membership(col, FilmFactory(title="Stalker"))
    col.refresh_from_db()
    assert "STALKER" in col.badge_svg.upper()
    assert "SOLARIS" in col.badge_svg.upper()  # the earlier film survives

    mutations.remove_membership(col, col.memberships.first().film)
    col.refresh_from_db()
    assert (
        col.badge_svg.upper().count("SOLARIS") + col.badge_svg.upper().count("STALKER")
        == 1
    )
