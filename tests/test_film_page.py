"""The public film page, ``/f/<tmdb_id>/``: one address per canon film that a
stranger, and a search engine, can open with no account. It is the member
drill-in's own Watch Guide body inside a public frame."""

import datetime
import json
import re

import pytest
from django.test import Client
from django.urls import reverse

from catalog.models import WatchGuide
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


def _points(tag):
    return [
        {"lead": f"{tag} claim {i}.", "text": f"{tag} support {i}."} for i in range(5)
    ]


def _film(**kw):
    kw.setdefault("title", "The Leopard")
    kw.setdefault("director", "Luchino Visconti")
    kw.setdefault("release_date", datetime.date(1963, 3, 27))
    kw.setdefault("overview", "A prince watches his world end.")
    film = FilmFactory(**kw)
    CollectionFilmFactory(film=film, collection=CollectionFactory(name="Auteur Set"))
    WatchGuide.objects.create(
        film=film, case=_points("Case"), briefing=_points("Briefing")
    )
    return film


def _url(film):
    return reverse("watch_guide_page", args=[film.tmdb_id])


def _get(film, client=None):
    r = (client or Client()).get(_url(film))
    return r, r.content.decode()


class TestAStrangerCanReadIt:
    def test_the_whole_guide_is_in_the_page_with_no_account(self):
        film = _film()
        r, html = _get(film)
        assert r.status_code == 200
        assert _url(film) == f"/f/{film.tmdb_id}/"
        # Every written point, not a teaser.
        for tag in ("Case", "Briefing"):
            for i in range(5):
                assert f"{tag} claim {i}." in html
                assert f"{tag} support {i}." in html
        assert "The Debrief" in html
        assert "A prince watches his world end." in html

    def test_every_section_starts_closed(self):
        _r, html = _get(_film())
        opened = dict(
            re.findall(r'<details class="wgsec" data-wg-section="(\w+)"( open)?>', html)
        )
        assert opened == {"case": "", "briefing": "", "debrief": ""}

    def test_the_film_is_the_pages_one_main_heading(self):
        _r, html = _get(_film())
        assert len(re.findall(r"<h1[ >]", html)) == 1
        assert re.search(r"<h1[^>]*>\s*The Leopard\s*</h1>", html)

    def test_a_film_outside_the_canon_has_no_page(self):
        outside = FilmFactory()
        assert (
            Client()
            .get(reverse("watch_guide_page", args=[outside.tmdb_id]))
            .status_code
            == 404
        )
        assert Client().get("/f/999999999/").status_code == 404

    def test_a_film_with_no_guide_yet_still_has_its_page(self):
        film = FilmFactory(title="Unwritten")
        CollectionFilmFactory(film=film)
        r, html = _get(film)
        assert r.status_code == 200
        assert "hasn&rsquo;t been written yet" in html

    def test_a_returning_member_who_is_logged_out_gets_the_page_not_the_welcome_screen(
        self,
    ):
        client = Client()
        client.cookies["cb_member"] = "true"
        r = client.get(_url(_film()), HTTP_ACCEPT="text/html")
        assert r.status_code == 200

    def test_the_tmdb_credit_is_on_the_page(self):
        _r, html = _get(_film())
        assert "not endorsed, certified, or otherwise approved by TMDB" in html


class TestWhatStaysForMembers:
    def test_a_visitor_gets_the_companion_and_it_saves_nothing_to_us(self):
        _r, html = _get(_film())
        tag = re.search(r"<button[^>]*data-wc-open[^>]*>", html, re.S).group(0)
        assert 'data-film-title="The Leopard"' in tag
        assert "data-tools=" in tag and "data-head=" in tag
        # No account, so no save address: the choice stays in the browser.
        assert "data-save-url" not in tag
        assert 'data-cb-event="film-page-companion"' in tag
        # The modal and its script come with the page.
        assert "data-wc-modal" in html and "data-wc-change" in html
        assert 'href="#join"' not in html.split('class="cb-join"')[0]

    def test_a_member_viewing_it_as_a_stranger_saves_to_their_account(self):
        film = _film()
        client = Client()
        client.force_login(UserFactory(ai_companion_tool="claude"))
        html = client.get(_url(film) + "?public=1").content.decode()
        tag = re.search(r"<button[^>]*data-wc-open[^>]*>", html, re.S).group(0)
        assert f'data-save-url="{reverse("ai_companion_save")}"' in tag
        assert 'data-tool="claude"' in tag

    def test_the_join_box_names_the_film_and_leads_to_the_wizard(self):
        _r, html = _get(_film())
        box = re.search(
            r'<aside class="cb-join" id="join">(.*?)</aside>', html, re.S
        ).group(1)
        assert "The Leopard" in box
        assert f'href="{reverse("home")}"' in box
        assert "Find out" in box
        assert "data-open-signin" in box

    def test_the_member_drill_in_is_unchanged(self):
        # Same partial, so the member's copy must not pick up the public
        # page's differences.
        film = _film()
        client = Client()
        client.force_login(UserFactory())
        html = client.get(reverse("watch_guide_fragment", args=[film.tmdb_id])).json()[
            "html"
        ]
        assert "data-wc-open" in html
        assert 'href="#join"' not in html
        assert '<details class="wgsec" data-wg-section="case">' in html
        assert 'class="wguide__deck"' not in html

    def test_a_signed_in_member_is_taken_to_their_own_drill_in(self):
        film, member = _film(), UserFactory()
        client = Client()
        client.force_login(member)
        r = client.get(_url(film))
        assert r.status_code == 302
        assert r["Location"] == f"/{member.profile_slug}/#/f/{film.tmdb_id}"


class TestWhatASearchEngineReads:
    def test_the_title_and_description_are_written_for_the_search(self):
        _r, html = _get(_film())
        title = re.search(r"<title>(.*?)</title>", html, re.S).group(1).strip()
        assert (
            title
            == "The Leopard (1963): Why Watch It and What to Know First · CineBrats"
        )
        desc = re.search(r'<meta name="description" content="([^"]*)"', html).group(1)
        assert "The Leopard (1963)" in desc
        assert "Luchino Visconti" in desc
        assert "spoiler-free" in desc

    def test_the_page_names_its_own_address_as_the_one_to_index(self):
        film = _film()
        _r, html = _get(film)
        canon = re.search(r'<link rel="canonical" href="([^"]*)"', html).group(1)
        assert canon == f"http://testserver/f/{film.tmdb_id}/"

    def test_it_describes_the_film_in_the_format_search_engines_parse(self):
        film = _film(runtime=186)
        _r, html = _get(film)
        raw = re.search(
            r'<script type="application/ld\+json">(.*?)</script>', html, re.S
        ).group(1)
        graph = {node["@type"]: node for node in json.loads(raw)["@graph"]}
        movie = graph["Movie"]
        assert movie["name"] == "The Leopard"
        assert movie["datePublished"] == "1963-03-27"
        assert movie["director"] == [{"@type": "Person", "name": "Luchino Visconti"}]
        assert movie["duration"] == "PT186M"
        assert movie["url"].endswith(f"/f/{film.tmdb_id}/")
        crumbs = [i["name"] for i in graph["BreadcrumbList"]["itemListElement"]]
        assert crumbs == ["The CineBrats Canon", "The Leopard"]

    def test_text_that_could_close_the_data_block_is_made_safe(self):
        film = _film(title="Evil </script><b>Film")
        _r, html = _get(film)
        raw = re.search(
            r'<script type="application/ld\+json">(.*?)</script>', html, re.S
        ).group(1)
        assert json.loads(raw)["@graph"][0]["name"] == "Evil </script><b>Film"
        assert "<b>Film" not in html

    def test_the_way_back_to_the_canon_is_a_plain_link(self):
        _r, html = _get(_film())
        assert f'<a href="{reverse("canon")}"' in html

    def test_two_directors_read_naturally(self):
        film = _film(title="Fargo", director="Joel Coen, Ethan Coen")
        _r, html = _get(film)
        desc = re.search(r'<meta name="description" content="([^"]*)"', html).group(1)
        assert "Joel Coen and Ethan Coen" in desc


class TestTheSitemap:
    def test_it_lists_every_canon_film_page_and_no_other(self):
        film, outside = _film(), FilmFactory()
        xml = Client().get("/sitemap.xml").content.decode()
        assert f"<loc>http://testserver/f/{film.tmdb_id}/</loc>" in xml
        assert f"/f/{outside.tmdb_id}/" not in xml

    def test_a_film_page_carries_the_day_its_guide_last_changed(self):
        film = _film()
        day = film.watch_guide.updated_at.date().isoformat()
        xml = Client().get("/sitemap.xml").content.decode()
        entry = re.search(
            rf"<url>\s*<loc>[^<]*/f/{film.tmdb_id}/</loc>(.*?)</url>", xml, re.S
        ).group(1)
        assert f"<lastmod>{day}</lastmod>" in entry
