"""The homepage (the sign-up wizard), /welcome/ and /guide/ carry a real title,
a description, a canonical address and a share image, each short enough to
show whole in a search result (ops.seo.page_seo)."""

import html
import re

import pytest
from django.contrib.staticfiles import finders
from django.test import RequestFactory
from django.urls import reverse

from ops.seo import SITE_SHARE_IMAGE, page_seo
from scoring.scoring import catalog_stats

PAGES = ("home", "welcome", "guide")


def _tag(body, pattern):
    m = re.search(pattern, body)
    assert m, pattern
    return html.unescape(m.group(1))


@pytest.mark.django_db
class TestTheCopy:
    @pytest.mark.parametrize("page", PAGES)
    def test_it_fits_a_search_result(self, page):
        seo = page_seo(RequestFactory().get("/"), page)
        assert 0 < len(seo["page_title"]) <= 60
        assert 0 < len(seo["meta_description"]) <= 160

    def test_the_homepage_names_the_score_the_canon_and_letterboxd(self):
        d = page_seo(RequestFactory().get("/"), "home")["meta_description"]
        assert "Cinephilia Score" in d
        assert f"{catalog_stats()['film_count']:,} films" in d
        assert "Letterboxd" in d

    def test_the_share_image_exists(self):
        assert finders.find(SITE_SHARE_IMAGE)


@pytest.mark.django_db
class TestThePages:
    @pytest.mark.parametrize(
        ("page", "url"),
        [("home", "/"), ("welcome", "/welcome/"), ("guide", "/guide/")],
    )
    def test_each_page_carries_its_tags(self, client, page, url):
        body = client.get(url).content.decode()
        seo = page_seo(RequestFactory().get("/"), page)
        assert _tag(body, r"<title>(.*?)</title>") == seo["page_title"]
        assert (
            _tag(body, r'<meta name="description" content="([^"]*)"')
            == seo["meta_description"]
        )
        canonical = _tag(body, r'<link rel="canonical" href="([^"]*)"')
        assert canonical.endswith(reverse(page))
        assert _tag(body, r'<meta property="og:image" content="([^"]*)"').endswith(
            SITE_SHARE_IMAGE
        )

    def test_the_wizard_at_its_own_address_points_at_the_homepage(self, client):
        body = client.get("/onboarding/").content.decode()
        canonical = _tag(body, r'<link rel="canonical" href="([^"]*)"')
        assert canonical.endswith("/") and "/onboarding/" not in canonical
