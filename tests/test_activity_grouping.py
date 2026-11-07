"""Activity tab (home_page.html): the dated log table groups by month while a
film's watch date falls in the current calendar year, and collapses to one
group per year once it doesn't — see accounts.views._home_log."""

import pytest
from django.utils import timezone

from tests.factories import FilmFactory, UserFactory, UserFilmFactory


def _logged(owner, dt):
    """A UserFilm watched on ``dt`` — what a real log (manual or Letterboxd
    import) leaves behind: a watch_date, which is what the diary groups on."""
    uf = UserFilmFactory(user=owner, film=FilmFactory())
    uf.watch_date = dt.date() if hasattr(dt, "date") else dt
    uf.save(update_fields=["watch_date"])
    return uf


@pytest.mark.django_db
class TestActivityGrouping:
    def test_current_year_by_month_past_years_by_year(self, client):
        owner = UserFactory(profile_slug="activity-owner", profile_private=False)
        now = timezone.now()
        this_year = now.year

        # Needs two distinct, already-elapsed months within the current
        # calendar year (both strictly before `now`, both in `this_year`) —
        # not constructible in January/February. Rare in practice and not
        # worth a time-freezing dependency just for this.
        if now.month < 3:
            pytest.skip("needs two elapsed months in the current year")

        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # The template's "Recently Watched" strip takes the newest 9 rows
        # before the month/year table even starts (log|slice:":9" /
        # log|slice:"9:") — these fillers occupy that strip so every row
        # below actually reaches the regrouped table. Dated `now`, so they
        # sort ahead of every date used below.
        for _ in range(9):
            _logged(owner, now)

        # Two watch dates in the current calendar year, one month apart —
        # should split into two month groups.
        month_a = midnight.replace(month=now.month - 1, day=1)
        month_b = midnight.replace(month=now.month - 2, day=1)
        _logged(owner, month_a)
        _logged(owner, month_a.replace(day=2))
        _logged(owner, month_b)

        # Two films from one full year back, different months — must collapse
        # into ONE "last year" group, not split by month.
        prior_year = midnight.replace(year=this_year - 1, month=6, day=1)
        _logged(owner, prior_year)
        _logged(owner, prior_year.replace(month=1))

        # One film two full years back — its own single-year group.
        two_years_back = midnight.replace(year=this_year - 2, month=6, day=1)
        _logged(owner, two_years_back)

        body = client.get(f"/{owner.profile_slug}/").content.decode()

        label_a = month_a.strftime("%b %Y")
        label_b = month_b.strftime("%b %Y")
        last_year_label = str(this_year - 1)
        two_years_ago_label = str(this_year - 2)

        for label in (label_a, label_b, last_year_label, two_years_ago_label):
            assert label in body, f"missing group header {label!r}"

        # Prior years never show a month-qualified label.
        assert prior_year.strftime("%b %Y") not in body
        assert prior_year.replace(month=1).strftime("%b %Y") not in body
        assert two_years_back.strftime("%b %Y") not in body

        # Reverse-chron order: current-year months (newest first), then each
        # prior year (newest first), one group apiece.
        order = [
            body.find(label)
            for label in (label_a, label_b, last_year_label, two_years_ago_label)
        ]
        assert order == sorted(order), "groups are not in reverse-chronological order"

        # The prior-year group carries its full film count (2), confirming both
        # months' films actually landed in one group. The count sits in the
        # period index beside the label, not in parentheses after it.
        last_year_pos = body.find(last_year_label)
        assert (
            '<em class="log2__n">2</em>' in body[last_year_pos : last_year_pos + 600]
        ), "the prior-year group should show a count of 2 in the period index"
