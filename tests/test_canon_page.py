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

    def test_random_is_gone(self, anon_client, canon):
        """The "pick something at random" tool was retired across the site:
        the /canon tool, its modal pane and the endpoint that fed its spin
        reel. A leftover reference means part of it survived the removal."""
        body = anon_client.get("/canon/").content.decode()
        assert "cnrnd" not in body
        assert "data-cnmodal-random" not in body
        assert "/canon/random-films/" not in body
        assert anon_client.get("/canon/random-films/").status_code == 404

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
    """A card used to swap the collection's body in on /canon/ itself. Each
    collection has a page of its own now (/c/<slug>/), so a card is a plain
    link there; the fragment the drill-ins fetch is unchanged."""

    def test_a_card_is_a_plain_link_to_the_collections_own_page(
        self, anon_client, canon
    ):
        body = anon_client.get("/canon/").content.decode()
        cards = re.findall(r'<a class="hub-card [^>]*>', body)
        assert cards
        for card in cards:
            assert re.search(r'href="/c/[a-z0-9-]+/"', card)

    def test_nothing_is_swapped_in_on_the_page_any_more(self, anon_client, canon):
        body = anon_client.get("/canon/").content.decode()
        for gone in ("data-cn-detail", "data-cn-back", "data-cn-body"):
            assert gone not in body

    def test_a_link_to_a_collections_old_address_is_sent_on(self, anon_client, canon):
        """The old address was a hash on this page (/canon/#/c/<slug>), which
        only the page's own script can read: it forwards to /c/<slug>/."""
        body = anon_client.get("/canon/").content.decode()
        assert r"match(/^#\/c\/([a-z0-9-]+)\/?$/i)" in body
        assert "location.replace('/c/' + " in body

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
        """Every collection's own page is one plain link away."""
        body = anon_client.get("/canon/").content.decode()
        for c in Collection.objects.all():
            assert f'href="/c/{c.slug}/"' in body


class TestCanonSearch:
    """The film half of the Search tool — /canon/search/. Collection names are
    searched off the already-rendered card grid instead; only films need a
    server round trip, since the public page ships no film data up front."""

    def test_a_matching_canon_film_is_found(self, anon_client, canon):
        film = FilmFactory(title="Stalker", release_date=date(1979, 1, 1))
        CollectionFilmFactory(collection=canon["movements"], film=film)
        body = anon_client.get("/canon/search/?q=stalk").json()
        assert body["ok"] is True
        assert body["films"] == [
            {
                "id": film.id,
                "title": "Stalker",
                "year": 1979,
                "director": "",
                "url": f"/f/{film.tmdb_id}/",
            }
        ]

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


class TestSeo:
    def test_it_ships_the_findability_basics(self, anon_client, canon):
        body = anon_client.get("/canon/").content.decode()
        assert re.search(
            r"<title>The Film Canon: [\d,]+ Essential Films to See · CineBrats</title>",
            body,
        )
        assert 'href="http://testserver/canon/"' in body
        assert 'name="description"' in body

    def test_the_description_names_what_people_search_for(self):
        from catalog.views import _canon_summary

        sections = [
            {
                "slug": "lists",
                "count": 9,
                "cards": [{"name": "Greatest 250 Films of All Time", "is_spine": True}],
            },
            {"slug": "movements", "count": 19, "cards": []},
            {"slug": "auteurs", "count": 71, "cards": []},
        ]
        assert _canon_summary(1109, 99, sections) == (
            "1,109 essential films in 99 collections: the Greatest 250 Films of "
            "All Time, 19 film movements and 71 great directors. Every film has a "
            "guide to why it matters."
        )

    def test_the_description_drops_what_the_canon_does_not_have(self):
        from catalog.views import _canon_summary

        sections = [{"slug": "movements", "count": 1, "cards": []}]
        assert _canon_summary(12, 1, sections) == (
            "12 essential films in 1 collection: 1 film movement. Every film has "
            "a guide to why it matters."
        )

    def test_an_empty_canon_still_has_a_description(self):
        from catalog.views import _canon_summary

        assert _canon_summary(0, 0, []) == (
            "0 essential films in 0 collections. Every film has a guide to why it "
            "matters."
        )

    def test_the_title_and_description_fit_a_search_result(self, anon_client, canon):
        body = anon_client.get("/canon/").content.decode()
        title = re.search(r"<title>(.*?)</title>", body).group(1)
        desc = re.search(r'<meta name="description" content="([^"]*)"', body).group(1)
        assert len(title) <= 60
        assert len(desc) <= 160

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
        assert items["itemListElement"][0]["url"].startswith("http://testserver/c/")

    def test_the_sitemap_offers_the_canon(self, anon_client, canon):
        """The public canon is the page to index. /canon/browse/ used to be
        Disallow'd alongside it; that page no longer exists."""
        assert (
            "<loc>http://testserver/canon/</loc>"
            in anon_client.get("/sitemap.xml").content.decode()
        )
        assert "/canon/browse/" not in anon_client.get("/robots.txt").content.decode()
