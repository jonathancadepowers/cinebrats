"""Activity tab (home_page.html): the dated log table groups films by the YEAR
they were watched — one group per year, the current year included — see
accounts.views._home_log and _log_group_key_label."""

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
    def test_every_year_is_one_group_the_current_year_included(self, client):
        owner = UserFactory(profile_slug="activity-owner", profile_private=False)
        now = timezone.now()
        this_year = now.year
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # The template's "Recently Watched" strip takes the newest 9 rows
        # before the grouped table even starts — these fillers occupy that
        # strip so every row below actually reaches the table.
        for _ in range(9):
            _logged(owner, now)

        # Two films in the current year — ONE group, never a month apiece.
        _logged(owner, midnight.replace(month=1, day=2))
        _logged(owner, midnight.replace(month=1, day=3))

        # Two films from one full year back, different months — one group.
        prior_year = midnight.replace(year=this_year - 1, month=6, day=1)
        _logged(owner, prior_year)
        _logged(owner, prior_year.replace(month=1))

        # One film two full years back — its own single-year group.
        two_years_back = midnight.replace(year=this_year - 2, month=6, day=1)
        _logged(owner, two_years_back)

        body = client.get(f"/{owner.profile_slug}/").content.decode()

        labels = (str(this_year), str(this_year - 1), str(this_year - 2))
        for key in labels:
            assert f'data-log2="{key}"' in body, f"missing group {key!r}"

        # No month-qualified group anywhere — not even for the current year.
        assert f'data-log2="{this_year}-' not in body
        assert midnight.replace(month=1, day=2).strftime("%b %Y") not in body
        assert prior_year.strftime("%b %Y") not in body

        # Reverse-chronological: this year, then each prior year.
        order = [body.find(f'data-log2="{key}"') for key in labels]
        assert order == sorted(order), "groups are not in reverse-chronological order"

        # Each group carries its full count in the period index: the current
        # year's two films (the nine head fillers are not in the table) and
        # the prior year's two.
        for key in labels[:2]:
            pos = body.find(f'data-log2="{key}"')
            assert '<em class="log2__n">2</em>' in body[pos : pos + 600], (
                f"group {key} should show a count of 2 in the period index"
            )
