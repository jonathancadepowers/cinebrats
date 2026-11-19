"""The public collection page, ``/c/<slug>/``: one address per collection that a
stranger, and a search engine, can open with no account. It is the drill-in's
own collection body inside a public frame, with each film linking on to its own
page."""

import datetime
import json
import re

import pytest
from django.test import Client
from django.urls import reverse

from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
    UserFactory,
    UserFilmFactory,
)

pytestmark = pytest.mark.django_db

ESSAY = "Visconti was a walking contradiction.\n\nSecond paragraph, below the fold."


def _collection(lens_slug="auteurs", lens_name="Auteurs", name="Luchino Visconti", n=2):
    lens = LensFactory(slug=lens_slug, name=lens_name)
    col = CollectionFactory(
        lens=lens,
        name=name,
        short_description="An Italian master of operatic epics.",
        description=ESSAY,
    )
    films = []
    for i in range(n):
        film = FilmFactory(
            title=f"Film {chr(65 + i)}", release_date=datetime.date(1950 + i, 1, 1)
        )
        CollectionFilmFactory(collection=col, film=film)
        films.append(film)
    return col, films


def _url(col):
    return reverse("collection_page", args=[col.slug])


def _get(col, client=None):
    r = (client or Client()).get(_url(col))
    return r, r.content.decode()


class TestAStrangerCanReadIt:
    def test_the_page_opens_with_no_account_at_a_short_address(self):
        col, _films = _collection()
        r, html = _get(col)
        assert r.status_code == 200
        assert _url(col) == f"/c/{col.slug}/"
        assert len(re.findall(r"<h1[ >]", html)) == 1
        assert re.search(r"<h1[^>]*>\s*Luchino Visconti\s*</h1>", html)
        assert "An Italian master of operatic epics." in html

    def test_the_whole_essay_is_in_the_page_not_only_the_part_above_show_more(self):
        _r, html = _get(_collection()[0])
        assert "walking contradiction" in html
        assert "Second paragraph, below the fold." in html

    def test_every_film_title_is_a_link_to_that_films_page(self):
        col, films = _collection(n=3)
        _r, html = _get(col)
        for film in films:
            href = reverse("watch_guide_page", args=[film.tmdb_id])
            assert re.search(
                rf'<a class="cfilm__title" href="{href}"[^>]*>\s*{film.title}\s*</a>',
                html,
            )
        # A link, so not also a pop-up trigger.
        assert not re.search(r'class="cfilm__title"[^>]*data-film', html)

    def test_nothing_on_it_is_about_the_reader(self):
        _r, html = _get(_collection()[0])
        for marker in (">My % Complete<", ">Your Rating<", 'class="cfilm__seen"'):
            assert marker not in html

    def test_an_unknown_collection_is_not_found(self):
        assert Client().get("/c/no-such-collection/").status_code == 404

    def test_a_returning_member_who_is_logged_out_gets_the_page(self):
        client = Client()
        client.cookies["cb_member"] = "true"
        r = client.get(_url(_collection()[0]), HTTP_ACCEPT="text/html")
        assert r.status_code == 200

    def test_the_way_back_and_the_way_in_are_both_there(self):
        _r, html = _get(_collection()[0])
        assert f'<a href="{reverse("canon")}"' in html
        box = re.search(
            r'<aside class="cb-join" id="join">(.*?)</aside>', html, re.S
        ).group(1)
        assert f'href="{reverse("home")}"' in box
        assert "How much of it have you seen?" in box

    def test_the_tmdb_credit_is_on_the_page(self):
        _r, html = _get(_collection()[0])
        assert "not endorsed, certified, or otherwise approved by TMDB" in html


class TestMembers:
    def test_a_signed_in_member_is_taken_to_their_own_drill_in(self):
        col, _films = _collection()
        member = UserFactory()
        client = Client()
        client.force_login(member)
        r = client.get(_url(col))
        assert r.status_code == 302
        assert r["Location"] == f"/{member.profile_slug}/#/c/{col.slug}"

    def test_a_member_can_ask_to_see_it_as_a_stranger_does(self):
        col, films = _collection()
        member = UserFactory()
        UserFilmFactory(user=member, film=films[0])
        client = Client()
        client.force_login(member)
        r = client.get(_url(col) + "?public=1")
        assert r.status_code == 200
        assert ">Your Rating<" not in r.content.decode()

    def test_the_member_drill_in_keeps_the_pop_up_and_gains_no_deck(self):
        col, films = _collection()
        member = UserFactory()
        client = Client()
        client.force_login(member)
        html = client.get(reverse("collection_fragment", args=[col.slug])).json()[
            "html"
        ]
        assert re.search(r'<span class="cfilm__title"[^>]*data-film', html)
        assert reverse("watch_guide_page", args=[films[0].tmdb_id]) not in html
        assert 'class="coll__deck"' not in html
        assert ">Your Rating<" in html


class TestWhatASearchEngineReads:
    @pytest.mark.parametrize(
        "lens_slug, lens_name, name, n, expected",
        [
            (
                "auteurs",
                "Auteurs",
                "Luchino Visconti",
                5,
                "Luchino Visconti: 5 Essential Films",
            ),
            (
                "movements",
                "Movements",
                "Italian Neorealism",
                9,
                "Italian Neorealism: 9 Essential Films",
            ),
            (
                "auteurs",
                "Auteurs",
                "One Film Wonder",
                1,
                "One Film Wonder: 1 Essential Film",
            ),
            (
                "lists",
                "Lists",
                "Greatest 250 Films of All Time",
                3,
                "Greatest 250 Films of All Time",
            ),
        ],
    )
    def test_the_title_says_what_the_page_holds(
        self, lens_slug, lens_name, name, n, expected
    ):
        col, _films = _collection(lens_slug, lens_name, name, n)
        _r, html = _get(col)
        title = re.search(r"<title>(.*?)</title>", html, re.S).group(1).strip()
        assert title == f"{expected} · CineBrats"

    def test_the_description_is_the_collections_own_summary(self):
        _r, html = _get(_collection()[0])
        desc = re.search(r'<meta name="description" content="([^"]*)"', html).group(1)
        assert desc == "An Italian master of operatic epics."

    def test_a_collection_with_no_summary_still_describes_itself(self):
        col, _films = _collection()
        col.short_description = ""
        col.save()
        _r, html = _get(col)
        desc = re.search(r'<meta name="description" content="([^"]*)"', html).group(1)
        assert "Luchino Visconti" in desc and "2" in desc

    def test_the_page_names_its_own_address_as_the_one_to_index(self):
        col, _films = _collection()
        _r, html = _get(col)
        canon = re.search(r'<link rel="canonical" href="([^"]*)"', html).group(1)
        assert canon == f"http://testserver/c/{col.slug}/"

    def test_its_films_are_listed_in_the_format_search_engines_parse(self):
        col, films = _collection(n=3)
        _r, html = _get(col)
        raw = re.search(
            r'<script type="application/ld\+json">(.*?)</script>', html, re.S
        ).group(1)
        graph = {node["@type"]: node for node in json.loads(raw)["@graph"]}
        listing = graph["ItemList"]
        assert listing["name"] == "Luchino Visconti"
        assert listing["numberOfItems"] == 3
        assert [i["url"] for i in listing["itemListElement"]] == [
            f"http://testserver/f/{f.tmdb_id}/" for f in films
        ]
        crumbs = [i["name"] for i in graph["BreadcrumbList"]["itemListElement"]]
        assert crumbs == ["The CineBrats Canon", "Luchino Visconti"]


class TestEverythingPointsAtTheNewAddress:
    def test_the_canon_page_links_each_card_to_the_collections_page(self):
        col, _films = _collection()
        html = Client().get(reverse("canon")).content.decode()
        card = re.search(r'<a class="hub-card [^>]*>', html).group(0)
        assert f'href="/c/{col.slug}/"' in card

    def test_an_old_hash_address_on_the_canon_page_is_forwarded(self):
        _collection()
        html = Client().get(reverse("canon")).content.decode()
        # The old address was /canon/#/c/<slug>; the page reads that hash on
        # load and replaces itself with the collection's own page.
        assert "location.replace('/c/' + " in html

    def test_the_canon_page_tells_search_engines_the_new_addresses(self):
        col, _films = _collection()
        html = Client().get(reverse("canon")).content.decode()
        ld = json.loads(
            re.search(r'application/ld\+json">(.*?)</script>', html, re.S).group(1)
        )
        urls = [i["url"] for i in ld["mainEntity"]["itemListElement"]]
        assert urls == [f"http://testserver/c/{col.slug}/"]

    def test_the_sitemap_lists_every_collection_page_and_drops_the_logger(self):
        col, films = _collection()
        xml = Client().get("/sitemap.xml").content.decode()
        assert f"<loc>http://testserver/c/{col.slug}/</loc>" in xml
        assert f"<loc>http://testserver/f/{films[0].tmdb_id}/</loc>" in xml
        assert "/logger/" not in xml
