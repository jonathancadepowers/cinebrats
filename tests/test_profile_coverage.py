"""The profile decade-coverage heatmap — per-decade share of canon films seen,
across film history from the earliest canon decade to today."""

from datetime import date

import pytest
from django.urls import reverse

from tests.factories import CollectionFilmFactory, UserFilmFactory


def _canon_film(year):
    return CollectionFilmFactory(
        film__release_date=date(year, 1, 1), film__poster_path="/p.jpg"
    ).film


@pytest.mark.django_db
class TestDecadeCoverage:
    def test_percentages_and_gaps_by_decade(self, member, member_client):
        # 1970s: 2 canon films, 1 seen -> 50%
        seen = _canon_film(1971)
        _canon_film(1975)
        UserFilmFactory(user=member, film=seen)
        # 1990s: 1 canon film, 0 seen -> 0%
        _canon_film(1993)

        resp = member_client.get(reverse("profile", args=[member.profile_slug]))
        assert resp.status_code == 200
        cov = {d["label"]: d for d in resp.context["decade_coverage"]}

        assert cov["1970s"]["total"] == 2
        assert cov["1970s"]["seen"] == 1
        assert cov["1970s"]["pct"] == 50
        assert cov["1990s"]["pct"] == 0  # has films, none seen (distinct from a gap)
        # the 1980s span has no canon films -> a gap (None), rendered empty
        assert cov["1980s"]["pct"] is None
        # the range runs to today, so the current decade is present
        assert "2020s" in cov

        body = resp.content.decode()
        assert 'class="cov"' in body  # the heatmap renders
        assert 'class="cov__pct">50%<' in body  # the % is printed inside the cell
        assert "1 of 2 films seen" in body  # the hover shows the raw totals
        assert 'class="cov__legend"' in body  # the always-visible legend
        assert 'id="live-decades"' in body  # sits above My Top Ten, still live-updates

    def test_two_digit_ticks_and_range_start(self, member, member_client):
        _canon_film(2001)
        resp = member_client.get(reverse("profile", args=[member.profile_slug]))
        cov = resp.context["decade_coverage"]
        # starts at the earliest canon decade (2000s), two-digit tick "00"
        assert cov[0]["label"] == "2000s"
        assert cov[0]["yy"] == "00"
