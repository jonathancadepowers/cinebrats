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

    def test_the_master_plate_foot_is_one_row_too(self):
        """The score line and the profile URL share a baseline, like every
        collection plate's FILMS count and URL do — at a type size that lets
        the long score line and a real URL fit side by side."""
        import re

        svg = badge.generate_summary_badge(
            "Jonathan Powers",
            "bigblackrobot",
            [("movements", "Movements", ["American Independent Cinema"])],
            400,
            films_total="1,100",
            score="334.22",
            score_max="1,222.20",
            profile_url="cinebrats.com/bigblackrobot",
        )
        score = re.search(
            r'<text x="\d+" y="(\d+)"[^>]*font-size="([\d.]+)"[^>]*>CINEPHILIA SCORE',
            svg,
        )
        url = re.search(
            r'<text x="\d+" y="(\d+)"[^>]*text-anchor="end"[^>]*font-size="([\d.]+)"',
            svg,
        )
        assert score and url
        assert score.group(1) == url.group(1)
        assert score.group(2) == url.group(2)
        assert 11 <= float(score.group(2)) <= 14

    def test_the_master_plate_drops_the_url_to_its_own_row_only_when_it_must(self):
        """A URL no type size can fit beside the score line falls to a second
        row rather than colliding with it."""
        import re

        svg = badge.generate_summary_badge(
            "Jonathan Powers",
            "x" * 30,
            [("movements", "Movements", ["A"])],
            1,
            score="1,000,334.22",
            score_max="1,222,222.20",
            profile_url="cinebrats.com/"
            + "x" * 30
            + "/some/very/long/path/that/cannot/fit",
        )
        score = re.search(r'<text x="\d+" y="(\d+)"[^>]*>CINEPHILIA SCORE', svg)
        url = re.search(r'<text x="\d+" y="(\d+)"[^>]*text-anchor="end"', svg)
        assert score and url
        assert int(url.group(1)) > int(score.group(1))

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


@pytest.mark.django_db
class TestBulkCreatedCollectionArt:
    """A collection whose films are attached in bulk after it is created — the
    AI build pipeline's shape — still ends up with art that lists them."""

    def test_the_art_is_reminted_after_a_bulk_create(self):
        """REGRESSION: Collection.save() mints the badge on CREATE, when the
        collection has no films yet, and the pipeline then writes its
        CollectionFilm rows directly rather than through add_membership (which
        re-mints per film). Nothing re-minted afterwards, so every AI-built
        collection carried a badge reading "FILMS 0" with an empty list."""
        from scoring.mutations import sync_collection_created

        col = CollectionFactory(name="Yorgos Lanthimos")
        # Art minted at create, before any film exists (the count renders with
        # a non-breaking space between the label and the number).
        assert "FILMS &#160;0" in (col.badge_svg or "")

        titles = ["Dogtooth", "The Lobster", "Poor Things"]
        for t in titles:
            CollectionFilmFactory(collection=col, film=FilmFactory(title=t))

        sync_collection_created(col)

        col.refresh_from_db()
        art = col.badge_svg or ""
        for t in titles:
            assert t.upper() in art, f"{t} missing from the badge"
        assert "FILMS &#160;0" not in art
        assert "FILMS &#160;3" in art

    def test_a_remint_failure_never_breaks_the_write(self, monkeypatch):
        """Badge art must not be able to fail an editorial write."""
        from scoring import mutations

        col = CollectionFactory(name="Noah Baumbach")
        CollectionFilmFactory(collection=col, film=FilmFactory(title="Frances Ha"))

        def boom(_c):
            raise RuntimeError("renderer exploded")

        monkeypatch.setattr("catalog.badge.mint", boom)
        event = mutations.sync_collection_created(col)  # must not raise
        assert event is not None


@pytest.mark.django_db
class TestABadgeNeverPrintsAnEmptyCollection:
    """REGRESSION: three live badges read "FILMS 0" over an empty list. Art that
    is missing is drawn from the collection's real films, and art that has gone
    stale is something the audit can name."""

    def _collection(self, name, titles):
        col = CollectionFactory(name=name)
        for t in titles:
            CollectionFilmFactory(collection=col, film=FilmFactory(title=t))
        return col

    def test_missing_art_is_drawn_from_the_real_films(self):
        from catalog import badge
        from catalog.models import Collection

        col = self._collection("Darren Aronofsky", ["Pi", "Black Swan"])
        Collection.objects.filter(pk=col.pk).update(badge_svg="")
        col.refresh_from_db()

        art = badge.render(col, "someone", "cinebrats.com/someone")
        assert "BLACK SWAN" in art
        assert "FILMS &#160;2" in art

    def test_the_audit_names_stale_art_and_only_stale_art(self):
        from catalog import badge

        stale = self._collection("Noah Baumbach", ["Frances Ha", "Marriage Story"])
        fresh = self._collection("Wes Anderson", ["Rushmore"])
        badge.mint(fresh)
        assert "FILMS &#160;0" in stale.badge_svg  # minted at create, no films yet

        found = {c.pk: (printed, actual) for c, printed, actual in badge.stale()}
        assert found == {stale.pk: (0, 2)}

    def test_the_check_command_reports_and_the_remint_clears_it(self, capsys):
        from django.core.management import call_command
        from django.core.management.base import CommandError

        self._collection("Yorgos Lanthimos", ["Dogtooth", "The Lobster"])
        with pytest.raises(CommandError):
            call_command("mint_badges", "--check")
        out = capsys.readouterr().out
        assert "STALE_BADGES=1" in out
        assert "Yorgos Lanthimos" in out

        call_command("mint_badges", "--all")
        capsys.readouterr()
        call_command("mint_badges", "--check")  # must not raise
        assert "STALE_BADGES=0" in capsys.readouterr().out

    def test_a_built_collection_gets_its_art_even_if_scoring_sync_fails(
        self, monkeypatch
    ):
        """The build used to re-mint only inside the scoring sync, whose failure
        it swallows — so a sync error left the empty create-time art in place."""
        from ai import pipeline

        col = self._collection("Bong Joon Ho", ["Parasite"])

        def boom(*a, **k):
            raise RuntimeError("sync failed")

        monkeypatch.setattr("scoring.mutations.sync_collection_created", boom)
        pipeline._record_collection_created(col)
        col.refresh_from_db()
        assert "PARASITE" in col.badge_svg
