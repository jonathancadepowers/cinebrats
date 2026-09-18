"""/canon/ — the public introduction to the canon.

Deliberately the simplest page on the site: the explanation, then one card per
collection. What's worth pinning: it opens logged out, it says the same thing to
everyone, it links every collection (it is the only page that does), and the
shuffle actually mixes the Lenses instead of clumping them.
"""

import json
import re
from datetime import date

import pytest

from catalog.models import Collection
from scoring.scoring import bump_canon_version
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
    UserFilmFactory,
)

# The member-only furniture that must never appear on the public page.
MEMBER_MARKUP = (
    '<div class="statbox">',
    '<span class="lensmeter"',
    'class="coll__stat coll__stat--seen"',
    "data-goal=",
)


@pytest.fixture
def canon(db):
    """A small canon with all three lenses represented."""
    made = {}
    for slug, name in (
        ("movements", "Movements"),
        ("auteurs", "Auteurs"),
        ("lists", "Lists"),
    ):
        lens = LensFactory(slug=slug, name=name)
        col = CollectionFactory(
            lens=lens, name=f"A {name} Collection", slug=f"a-{slug}"
        )
        for i in range(2):
            CollectionFilmFactory(
                collection=col, film=FilmFactory(poster_path=f"/{slug}{i}.jpg")
            )
        made[slug] = col
    bump_canon_version()
    return made


class TestItIsPublic:
    def test_a_logged_out_visitor_can_read_it(self, anon_client, canon):
        r = anon_client.get("/canon/")
        assert r.status_code == 200
        assert "The Film Canon" in r.content.decode()

    def test_it_shows_the_four_headline_figures(self, anon_client, canon):
        """Replaced the explanatory paragraph with a clean metrics row: a
        breakdown of collections by Lens, films, the time frame, and points."""
        body = anon_client.get("/canon/").content.decode()
        labels = re.findall(r'<span class="cn__fig__l">([^<]+)</span>', body)
        assert labels == [
            "CineBrats Collections",
            "Films in the CineBrats Canon",
            "Time Frame Covered",
            "Max Cinephilia Points Available",
        ]
        assert "–" in re.search(
            r'Time Frame Covered</span><span class="cn__fig__v">([^<]*)', body
        ).group(1)

    def test_the_collections_figure_is_a_lens_breakdown(self, anon_client, canon):
        """The big number every sibling box gets, plus a real proportional
        colour bar (coloured to match the cards below) sized by share of the
        total. No visible numbers, no legend — identity only shows up on
        hover/focus, in the tooltip."""
        from catalog.views import CANON_CARD_COLORS

        body = anon_client.get("/canon/").content.decode()
        viz = re.search(
            r'<div class="cn__fig cn__fig--viz">(.*?)</div>\s*<div class="cn__fig">',
            body,
            re.S,
        ).group(1)
        assert re.search(
            r'<span class="cn__fig__v cn__viz__n">' + str(len(canon)) + r"</span>",
            viz,
        )
        segs = re.findall(
            r'class="cn__viz__seg" style="width:([\d.]+)%;background:(#[0-9a-f]{6})" data-tip="([^"]+)"',
            viz,
        )
        assert len(segs) == 3  # every Lens represented in this fixture
        assert {c for _, c, _ in segs} == set(CANON_CARD_COLORS.values())
        total_pct = sum(float(p) for p, _, _ in segs)
        assert (
            99.5 <= total_pct <= 100.5
        )  # rounds to ~100%, not exactly by construction
        # a Lens's name is only ever inside an attribute (the tooltip, and the
        # aggregate aria-label for screen readers) — strip both and confirm
        # nothing visible on the page names them
        visible = re.sub(r'(?:data-tip|aria-label)="[^"]*"', "", viz)
        assert not re.search(r"\bMovements?\b|\bAuteurs?\b|\bLists?\b", visible)
        for _, _, tip in segs:
            assert "&mdash;" in tip  # "<name> &mdash; <count>"

    def test_every_collection_is_a_card_carrying_only_its_name(
        self, anon_client, canon
    ):
        body = anon_client.get("/canon/").content.decode()
        cards = re.findall(r'<a class="cn__card".*?</a>', body, re.S)
        assert len(cards) == Collection.objects.count()
        for card in cards:
            assert 'class="cn__card__n1">' in card
            assert 'class="cn__card__lens"' in card
            # size and date range, and nothing beyond that — no posters, no
            # tiles, nothing belonging to a viewer
            assert re.search(r'<span class="cn__card__m">\d+ films?', card)
            assert "image.tmdb.org" not in card

    def test_a_multi_word_name_breaks_after_its_first_word(self, anon_client, db):
        """Not left to the browser's own wrapping at the card's width — a name
        breaks after word one even when it would otherwise fit on one line."""
        lens = LensFactory(slug="auteurs", name="Auteurs")
        CollectionFactory(lens=lens, name="Alfred Hitchcock", slug="hitch")
        bump_canon_version()
        body = anon_client.get("/canon/").content.decode()
        card = re.search(
            r'<a class="cn__card" href="#/c/hitch".*?</a>', body, re.S
        ).group(0)
        assert '<span class="cn__card__n1">Alfred</span>' in card
        assert '<span class="cn__card__n2">Hitchcock</span>' in card

    def test_a_long_remainder_wraps_rather_than_truncates(self, anon_client, db):
        """The rule changed mid-session: a name that organically needs a third
        or fourth line gets it, instead of being cut off with an ellipsis."""
        body = anon_client.get("/canon/").content.decode()
        assert "white-space:nowrap" not in re.search(
            r"\.cn__card__n2\{[^}]+\}", body
        ).group(0)
        assert "align-items:start" in re.search(
            r"\.cn__grid\{[^}]+\}", body, re.S
        ).group(0)

    def test_a_one_word_name_has_no_second_line(self, anon_client, db):
        lens = LensFactory(slug="movements", name="Movements")
        CollectionFactory(lens=lens, name="Mumblecore", slug="mumble")
        bump_canon_version()
        body = anon_client.get("/canon/").content.decode()
        card = re.search(
            r'<a class="cn__card" href="#/c/mumble".*?</a>', body, re.S
        ).group(0)
        assert '<span class="cn__card__n1">Mumblecore</span>' in card
        assert "cn__card__n2" not in card

    def test_a_cards_colour_is_its_lens_not_a_random_pick(self, anon_client, canon):
        """Exactly three colours on the page, one per Lens, so colour carries
        information (Movement/Auteur/List) instead of decorating at random."""
        from catalog.views import CANON_CARD_COLORS

        body = anon_client.get("/canon/").content.decode()
        cards = re.findall(r'<a class="cn__card".*?</a>', body, re.S)
        assert len(cards) == len(canon)
        seen_colors = set()
        for card in cards:
            slug = re.search(r'data-lens="([a-z]+)"', card).group(1)
            bg = re.search(r'style="background:(#[0-9a-f]{6})', card).group(1)
            assert bg == CANON_CARD_COLORS[slug], f"{slug} card used the wrong colour"
            seen_colors.add(bg)
        assert seen_colors == set(CANON_CARD_COLORS.values())

    def test_the_order_reshuffles_and_mixes_the_lenses(self, anon_client, db):
        """A plain shuffle clumps, because most collections are Auteurs. Build a
        lopsided canon and check the Lenses still interleave."""
        lenses = {
            slug: LensFactory(slug=slug, name=slug.title())
            for slug in ("movements", "auteurs", "lists")
        }
        for slug, n in (("auteurs", 20), ("movements", 6), ("lists", 3)):
            for i in range(n):
                CollectionFactory(
                    lens=lenses[slug], name=f"{slug} {i}", slug=f"{slug}-{i}"
                )
        bump_canon_version()

        def order(body):
            return re.findall(r'href="#/c/([a-z0-9-]+)"', body)

        def lens_seq(body):
            return re.findall(r'class="cn__card__lens" data-lens="([a-z]+)"', body)

        first = anon_client.get("/canon/").content.decode()
        second = anon_client.get("/canon/").content.decode()
        assert order(first) != order(second)  # reshuffled
        assert set(order(first)) == set(order(second))  # same collections
        seq = lens_seq(first)
        assert seq, "cards should carry a lens mark"
        # a run of the dominant lens across a whole row of four means it clumped
        assert not any(len(set(seq[i : i + 4])) == 1 for i in range(len(seq) - 3)), (
            f"lenses clumped: {seq}"
        )

    def test_it_offers_the_five_canon_tools(self, anon_client, canon):
        """Criteria / Search / Random / Recommend / Filter, each a tooltipped
        control opening a dialog. The tools themselves are still placeholders."""
        body = anon_client.get("/canon/").content.decode()
        tools = re.findall(r'data-cntool="([a-z]+)"', body)
        assert tools == ["criteria", "search", "random", "recommend", "filter"]
        for button in re.findall(r"<button[^>]*data-cntool=.*?</button>", body, re.S):
            assert "data-tip=" in button  # named by tooltip, not a label
            assert 'aria-haspopup="dialog"' in button
        assert "data-cnmodal" in body

    def test_a_returning_member_is_not_bounced_to_welcome(self, anon_client, canon):
        anon_client.cookies["cb_member"] = "true"
        assert anon_client.get("/canon/", HTTP_ACCEPT="text/html").status_code == 200


class TestItIsAboutNobody:
    def test_no_member_furniture_for_a_logged_out_visitor(self, anon_client, canon):
        body = anon_client.get("/canon/").content.decode()
        for marker in MEMBER_MARKUP:
            assert marker not in body, f"{marker} leaked onto the public page"

    def test_no_member_furniture_for_a_signed_in_member_either(
        self, member_client, member, canon
    ):
        """The page is about the canon, not the reader — even a member who has
        seen these films gets the same page."""
        film = canon["movements"].memberships.first().film
        UserFilmFactory(user=member, film=film)
        bump_canon_version()
        body = member_client.get("/canon/").content.decode()
        for marker in MEMBER_MARKUP:
            assert marker not in body
        assert 'class="coll__tile coll__tile--seen"' not in body

    def test_it_says_the_same_thing_to_a_member(self, member_client, canon):
        """There is no member variant of this page any more — /canon/browse/ was
        retired, and a member's own progress lives on their page's Canon tab. So
        the member-only furniture must be absent here for EVERYONE."""
        body = member_client.get("/canon/").content.decode()
        for marker in MEMBER_MARKUP:
            assert marker not in body


class TestTheDrillIn:
    """Clicking a card swaps in the collection's body without leaving /canon/."""

    def test_the_cards_have_a_real_href_not_a_bare_click_handler(
        self, anon_client, canon
    ):
        """There is no standalone page per collection, so the card's href IS
        the collection's address — a same-page hash the JS intercepts to drive
        the swap, but a real, bookmarkable value either way."""
        body = anon_client.get("/canon/").content.decode()
        for card in re.findall(r'<a class="cn__card"[^>]*>', body):
            assert re.search(r'href="#/c/[a-z0-9-]+"', card)
            assert "data-cn-slug=" in card

    def test_the_masthead_and_tools_sit_outside_the_stage(self, anon_client, canon):
        """They have to stay put while a collection is open."""
        body = anon_client.get("/canon/").content.decode()
        stage = body.index("data-cn-stage")
        for marker in ("cn__title", "cn__deck", "cn__figs", '"cntools"'):
            assert body.index(marker) < stage

    def test_the_drilled_in_view_has_a_way_back(self, anon_client, canon):
        body = anon_client.get("/canon/").content.decode()
        assert "data-cn-back" in body
        assert "cn-backbar" in body

    def test_the_public_fragment_drops_the_viewer_and_the_second_hero(
        self, member_client, member, canon
    ):
        """The panel must not stack a second big title under the page's own, and
        must not become personal just because a member opened it."""
        slug = canon["movements"].slug
        film = canon["movements"].memberships.first().film
        UserFilmFactory(user=member, film=film)
        payload = member_client.get(f"/c/{slug}/fragment/?public=1").json()
        assert payload["ok"] and payload["name"] and payload["lens"]
        assert 'class="coll__title"' not in payload["html"]
        for marker in ("My % Complete", "Your Rating", "cfilm__seen"):
            assert marker not in payload["html"]

    def test_the_member_drill_in_is_unchanged(self, member_client, member, canon):
        """Without ?public=1 the fragment is still the member's own view."""
        slug = canon["movements"].slug
        film = canon["movements"].memberships.first().film
        UserFilmFactory(user=member, film=film)
        payload = member_client.get(f"/c/{slug}/fragment/").json()
        assert 'class="coll__title"' in payload["html"]
        assert "Your Rating" in payload["html"]


class TestItIsTheHub:
    def test_it_links_every_collection(self, anon_client, canon):
        """There is no standalone page per collection — the card's own href IS
        the collection's address (a URL hash into this same page's drill-in)."""
        body = anon_client.get("/canon/").content.decode()
        for c in Collection.objects.all():
            assert f'href="#/c/{c.slug}"' in body

    def test_the_drill_in_has_a_prominent_way_back(self, anon_client, canon):
        """Not a small breadcrumb — a full-width bar that's hard to miss,
        standing in for the "you are here" state the deleted standalone page
        used to carry on its own address bar."""
        body = anon_client.get("/canon/").content.decode()
        bar = re.search(
            r'<button[^>]*class="cn-backbar"[^>]*>(.*?)</button>', body, re.S
        )
        assert bar
        assert "data-cn-back" in bar.group(0)
        assert "CineBrats canon" in bar.group(1)


class TestCanonSearch:
    """The film half of the Search tool — /canon/search/. Collection names are
    searched off the already-rendered card grid instead; only films need a
    server round trip, since the public page ships no film data up front."""

    def test_a_matching_canon_film_is_found(self, anon_client, canon):
        film = FilmFactory(title="Stalker", release_date=date(1979, 1, 1))
        CollectionFilmFactory(collection=canon["movements"], film=film)
        body = anon_client.get("/canon/search/?q=stalk").json()
        assert body["ok"] is True
        assert body["films"] == [{"id": film.id, "title": "Stalker", "year": 1979}]

    def test_a_short_query_returns_nothing(self, anon_client, canon):
        film = FilmFactory(title="Stalker")
        CollectionFilmFactory(collection=canon["movements"], film=film)
        body = anon_client.get("/canon/search/?q=s").json()
        assert body["films"] == []

    def test_a_film_in_no_collection_is_not_found(self, anon_client, canon):
        """Search is scoped to the canon — a Track-only or orphaned film isn't
        part of it, same rule the shared film modal's data uses."""
        FilmFactory(title="Stalker")  # never given a membership
        body = anon_client.get("/canon/search/?q=stalk").json()
        assert body["films"] == []

    def test_it_works_logged_out(self, anon_client, canon):
        """No login wall — a public page's search must work for anyone."""
        film = FilmFactory(title="Stalker")
        CollectionFilmFactory(collection=canon["movements"], film=film)
        resp = anon_client.get("/canon/search/?q=stalk")
        assert resp.status_code == 200


class TestCanonRandomFilms:
    """The film half of the Random tool — /canon/random-films/. A small random
    sample of canon films for the spin reel, not the full canon."""

    def test_it_returns_canon_films_only(self, anon_client, canon):
        film = FilmFactory(title="Stalker")
        CollectionFilmFactory(collection=canon["movements"], film=film)
        orphan = FilmFactory(title="Never In A Collection")
        bump_canon_version()
        body = anon_client.get("/canon/random-films/").json()
        assert body["ok"] is True
        ids = {f["id"] for f in body["films"]}
        assert film.id in ids
        assert orphan.id not in ids

    def test_it_caps_the_sample(self, anon_client, canon):
        for i in range(30):
            CollectionFilmFactory(
                collection=canon["movements"], film=FilmFactory(title=f"Film {i}")
            )
        bump_canon_version()
        body = anon_client.get("/canon/random-films/").json()
        assert len(body["films"]) <= 24

    def test_it_works_logged_out(self, anon_client, canon):
        resp = anon_client.get("/canon/random-films/")
        assert resp.status_code == 200


class TestCollectionPosterSample:
    """/c/<slug>/posters/ — the card grid's idle-space filler. A random
    sample of poster URLs for one collection, scoped to that collection only
    and never counting a film with no poster."""

    def test_it_returns_only_that_collections_posters(self, anon_client, canon):
        # The fixture already seeds 2 posters into "movements" — this checks
        # a third one is included and the sibling lens's poster is not.
        film = FilmFactory(title="Stalker", poster_path="/stalker.jpg")
        CollectionFilmFactory(collection=canon["movements"], film=film)
        other_film = FilmFactory(title="Elsewhere", poster_path="/elsewhere.jpg")
        CollectionFilmFactory(collection=canon["auteurs"], film=other_film)
        body = anon_client.get(f"/c/{canon['movements'].slug}/posters/?n=8").json()
        assert body["ok"] is True
        assert len(body["posters"]) == 3
        assert film.poster_url in body["posters"]
        assert other_film.poster_url not in body["posters"]

    def test_a_film_with_no_poster_is_excluded(self, anon_client, canon):
        film = FilmFactory(title="No Poster", poster_path="")
        CollectionFilmFactory(collection=canon["movements"], film=film)
        body = anon_client.get(f"/c/{canon['movements'].slug}/posters/").json()
        # Only the 2 posters the fixture already seeded — the poster-less one
        # never counts, and none of its entries are blank.
        assert len(body["posters"]) == 2
        assert all(body["posters"])

    def test_it_caps_at_a_dozen(self, anon_client, canon):
        for i in range(20):
            CollectionFilmFactory(
                collection=canon["movements"],
                film=FilmFactory(title=f"Film {i}", poster_path=f"/{i}.jpg"),
            )
        body = anon_client.get(f"/c/{canon['movements'].slug}/posters/?n=50").json()
        assert len(body["posters"]) <= 12

    def test_it_works_logged_out(self, anon_client, canon):
        resp = anon_client.get(f"/c/{canon['movements'].slug}/posters/")
        assert resp.status_code == 200

    def test_unknown_slug_404s(self, anon_client, canon):
        resp = anon_client.get("/c/not-a-real-collection/posters/")
        assert resp.status_code == 404


class TestSeo:
    def test_it_ships_the_findability_basics(self, anon_client, canon):
        body = anon_client.get("/canon/").content.decode()
        assert (
            "<title>The Film Canon — Movements, Auteurs and Lists · CineBrats</title>"
            in body
        )
        assert 'href="http://testserver/canon/"' in body
        assert 'name="description"' in body

    def test_the_browse_tool_carries_none_of_that_metadata(self, member_client, canon):
        """Only one of the two pages should be indexed, so only one claims to be."""
        body = member_client.get("/canon/browse/").content.decode()
        assert 'rel="canonical"' not in body
        assert "application/ld+json" not in body

    def test_the_collections_are_described_as_a_list(self, anon_client, canon):
        body = anon_client.get("/canon/").content.decode()
        ld = json.loads(
            re.search(r'application/ld\+json">(.*?)</script>', body, re.S).group(1)
        )
        items = ld["mainEntity"]
        assert items["numberOfItems"] == Collection.objects.count()
        assert items["itemListElement"][0]["url"].startswith(
            "http://testserver/canon/#/c/"
        )

    def test_the_sitemap_offers_the_canon(self, anon_client, canon):
        """The public canon is the page to index. /canon/browse/ used to be
        Disallow'd alongside it; that page no longer exists."""
        assert (
            "<loc>http://testserver/canon/</loc>"
            in anon_client.get("/sitemap.xml").content.decode()
        )
        assert "/canon/browse/" not in anon_client.get("/robots.txt").content.decode()
