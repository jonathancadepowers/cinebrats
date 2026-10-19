"""Activity log lazy-loading: only the first (expanded-by-default) group's
rows ship on first paint; every other group is a bare header until fetched
via /<slug>/activity-log-group/?group=<key> — see accounts.views._home_log /
_home_log_group_rows / activity_log_group."""

from decimal import Decimal

import pytest
from django.utils import timezone

from tests.factories import FilmFactory, UserFactory, UserFilmFactory


def _logged(owner, dt, undated=False, title=None):
    """``undated=True`` is the new "backdated": no watch date at all."""
    film = FilmFactory(title=title) if title else FilmFactory()
    uf = UserFilmFactory(user=owner, film=film)
    uf.watch_date = None if undated else (dt.date() if hasattr(dt, "date") else dt)
    uf.save(update_fields=["watch_date"])
    return uf


@pytest.mark.django_db
class TestActivityLazyLoad:
    def _owner_with_two_months(self, private=False):
        owner = UserFactory(profile_slug="lazy-owner", profile_private=private)
        now = timezone.now()
        if now.month < 3:
            pytest.skip("needs two elapsed months in the current year")
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        for _ in range(9):
            _logged(owner, now)  # fills the "Recently Watched" head
        month_a = midnight.replace(month=now.month - 1, day=1)  # first table group
        month_b = midnight.replace(month=now.month - 2, day=1)  # second table group
        _logged(owner, month_a, title="Month A Film")
        _logged(owner, month_b, title="Month B Film")
        return owner, month_a, month_b

    def test_only_first_group_ships_rows(self, client):
        owner, _month_a, month_b = self._owner_with_two_months()
        body = client.get(f"/{owner.profile_slug}/").content.decode()

        # Scope to the Activity tab's dated log table specifically — both
        # titles legitimately appear elsewhere on the page regardless (the
        # Film Log tab's "Films Watched" tiles are unrelated to this
        # lazy-loading change and show every logged film).
        table_start = body.find('<table class="log">')
        table_end = body.find("</table>", table_start)
        log_table = body[table_start:table_end]

        # First group's own film is rendered...
        assert "Month A Film" in log_table
        # ...the second group's film is not — only its header/count exists.
        assert "Month B Film" not in log_table
        label_b = month_b.strftime("%b %Y")
        assert label_b in log_table  # header still present
        assert f'data-log-sec="{month_b.strftime("%Y-%m")}"' in log_table

    def test_endpoint_returns_the_requested_groups_rows(self, client):
        owner, _month_a, month_b = self._owner_with_two_months()
        key = month_b.strftime("%Y-%m")
        resp = client.get(f"/{owner.profile_slug}/activity-log-group/?group={key}")
        data = resp.json()
        assert data["ok"] is True
        titles = [r["title"] for r in data["rows"]]
        assert titles == ["Month B Film"]
        assert data["rows"][0]["logged_dt"]  # serialized, present

    def test_endpoint_rejects_unparseable_key(self, client):
        owner, *_ = self._owner_with_two_months()
        resp = client.get(f"/{owner.profile_slug}/activity-log-group/?group=not-a-key")
        assert resp.status_code == 400
        assert resp.json()["ok"] is False

    def test_endpoint_respects_private_profile(self, client):
        owner, _month_a, month_b = self._owner_with_two_months(private=True)
        key = month_b.strftime("%Y-%m")
        resp = client.get(f"/{owner.profile_slug}/activity-log-group/?group={key}")
        assert resp.status_code == 404

    def test_backdated_group_lazy_loads_alphabetically(self, client):
        owner = UserFactory(profile_slug="lazy-bd-owner", profile_private=False)
        _logged(owner, timezone.now(), undated=True, title="Zeta Film")
        _logged(owner, timezone.now(), undated=True, title="Alpha Film")

        body = client.get(f"/{owner.profile_slug}/").content.decode()
        assert "Unknown Watch Date" in body
        # Scope to the Activity tab's backdated table specifically — both
        # titles legitimately appear elsewhere on the page regardless of tab
        # (the Film Log tab's "Films Watched" tiles are unrelated to this
        # lazy-loading change and show every logged film, backdated or not).
        bd_start = body.find('class="log log--backdated"')
        bd_table = body[bd_start : bd_start + 2000]
        assert "(2)" in bd_table
        assert "Zeta Film" not in bd_table
        assert "Alpha Film" not in bd_table

        resp = client.get(f"/{owner.profile_slug}/activity-log-group/?group=bd")
        data = resp.json()
        assert [r["title"] for r in data["rows"]] == ["Alpha Film", "Zeta Film"]


@pytest.mark.django_db
class TestFilmsWatchedLazyLoad:
    """The "Films Watched" resonance bands (Film Log tab): only the first
    ``shown`` (50) tiles per band ship on first paint; the rest are fetched
    via /<slug>/activity-watched-group/?group=<key>&offset=<n> — see
    accounts.views._home_watched_groups / _home_watched_group_rows /
    activity_watched_group."""

    def _owner_with_deep_resonance_films(self, count, private=False):
        owner = UserFactory(profile_slug="watched-lazy-owner", profile_private=private)
        for i in range(count):
            film = FilmFactory(title=f"Deep Film {i:02d}")
            UserFilmFactory(user=owner, film=film, rating=Decimal("0.80"))
        return owner

    def test_only_the_first_shown_tiles_ship(self, client):
        owner = self._owner_with_deep_resonance_films(60)
        body = client.get(f"/{owner.profile_slug}/").content.decode()

        start = body.find("data-watchgroup-tiles")
        end = body.find("</div>", start)
        tiles_html = body[start:end]
        assert tiles_html.count("data-film-id=") == 50
        assert 'data-watch-more="0"' in body
        assert 'data-watch-offset="50"' in body
        assert "Show All 60 Films" in body

    def test_the_band_header_counts_the_whole_band_not_the_tiles_on_screen(
        self, client
    ):
        """The count sits at the right edge of the band's label, and it is the
        size of the BAND. Only the first 50 tiles are rendered, so a count
        taken from what is on screen would read 50 until someone pressed
        "Show all" — and then change under them."""
        owner = self._owner_with_deep_resonance_films(60)
        body = client.get(f"/{owner.profile_slug}/").content.decode()

        start = body.find('class="watchgroup__label"')
        label = body[start : body.find("</div>", start)]
        assert '<span class="watchgroup__n">60 Films</span>' in label

    def test_a_band_holding_one_film_says_film_not_films(self, client):
        owner = self._owner_with_deep_resonance_films(1)
        body = client.get(f"/{owner.profile_slug}/").content.decode()
        assert '<span class="watchgroup__n">1 Film</span>' in body

    def test_endpoint_returns_the_remaining_tiles(self, client):
        owner = self._owner_with_deep_resonance_films(60)
        resp = client.get(
            f"/{owner.profile_slug}/activity-watched-group/?group=0&offset=50"
        )
        data = resp.json()
        assert data["ok"] is True
        assert len(data["rows"]) == 10

    def test_a_perfect_rating_is_not_lost_by_the_expander(self, client):
        """REGRESSION: the top band's upper bound is the sentinel 1.001, and
        Django quantizes a lookup value to the field's 2 decimal places — so
        the expander's ``rating__lt=1.001`` became ``rating < 1.00`` and
        excluded every film rated exactly 1.00. Those sort first, so they
        filled the 50 the page shows, and the expander then sliced [50:] out
        of a set that did not contain them: it returned films that were never
        next, and for a member with under 50 films rated 0.75-0.99 it returned
        nothing at all — the button appeared dead.
        """
        owner = UserFactory(profile_slug="perfect-rating-owner")
        # 55 at a perfect 1.00, 5 just below. The page shows 50 (all 1.00s),
        # leaving 5 more 1.00s and the 5 lower ones for the expander.
        for i in range(55):
            UserFilmFactory(
                user=owner,
                film=FilmFactory(title=f"Perfect {i:02d}"),
                rating=Decimal("1.00"),
            )
        for i in range(5):
            UserFilmFactory(
                user=owner,
                film=FilmFactory(title=f"Near {i:02d}"),
                rating=Decimal("0.80"),
            )
        body = client.get(f"/{owner.profile_slug}/").content.decode()
        assert "Show All 60 Films" in body

        resp = client.get(
            f"/{owner.profile_slug}/activity-watched-group/?group=0&offset=50"
        )
        rows = resp.json()["rows"]
        # Every one of the 60 is reachable: 50 on the page + 10 from here.
        assert len(rows) == 10
        # And it continues where the page stopped rather than restarting
        # inside a differently-filtered set — the 5 unshown 1.00s come first.
        assert [r["title"] for r in rows[:5]] == [
            f"Perfect {i:02d}" for i in range(50, 55)
        ]
        assert {r["title"] for r in rows[5:]} == {f"Near {i:02d}" for i in range(5)}

    def test_the_page_and_the_expander_bucket_identically(self, client):
        """They are one pass now (``_watched_band_ids``). Two implementations
        of "which band is this film in" is what drifted in the first place."""
        from accounts.views import (
            _canon_maps,
            _home_watched_group_rows,
            _home_watched_groups,
        )

        owner = UserFactory(profile_slug="bucket-parity-owner")
        for rating in ("1.00", "0.75", "0.50", "0.25", "0.00"):
            for i in range(3):
                UserFilmFactory(
                    user=owner,
                    film=FilmFactory(title=f"{rating}-{i}"),
                    rating=Decimal(rating),
                )
        maps = _canon_maps()
        for g in _home_watched_groups(owner, maps):
            rest = _home_watched_group_rows(owner, maps, g["key"], len(g["films"]))
            assert len(g["films"]) + len(rest) == g["total"], g["phrase"]

    def test_endpoint_rejects_an_unknown_band_key(self, client):
        owner = self._owner_with_deep_resonance_films(1)
        resp = client.get(
            f"/{owner.profile_slug}/activity-watched-group/?group=nonsense&offset=0"
        )
        assert resp.status_code == 400
        assert resp.json()["ok"] is False

    def test_endpoint_rejects_a_bad_offset(self, client):
        owner = self._owner_with_deep_resonance_films(1)
        resp = client.get(
            f"/{owner.profile_slug}/activity-watched-group/?group=0&offset=-1"
        )
        assert resp.status_code == 400

    def test_endpoint_respects_private_profile(self, client):
        owner = self._owner_with_deep_resonance_films(60, private=True)
        resp = client.get(
            f"/{owner.profile_slug}/activity-watched-group/?group=0&offset=50"
        )
        assert resp.status_code == 404

    def test_unrated_group_lazy_loads_too(self, client):
        owner = UserFactory(profile_slug="watched-lazy-unrated", profile_private=False)
        for i in range(55):
            film = FilmFactory(title=f"Unrated Film {i:02d}")
            UserFilmFactory(user=owner, film=film, rating=None)

        body = client.get(f"/{owner.profile_slug}/").content.decode()
        assert 'data-watch-more="unrated"' in body
        assert 'data-watch-offset="50"' in body

        resp = client.get(
            f"/{owner.profile_slug}/activity-watched-group/?group=unrated&offset=50"
        )
        data = resp.json()
        assert data["ok"] is True
        assert len(data["rows"]) == 5


class TestLazyLoaderSurvivesALiveRefresh:
    """A month expanding to nothing, reported in production.

    ``#live-activity``'s innerHTML is REPLACED on every ``cb:film-logged`` /
    ``cb:film-unlogged`` (and any ``CBHomeRefresh``), so the ``.act-view`` node
    is a different element from then on. The loader used to capture that node
    once at page load and gate on ``view.contains(head)``; after the first
    log/unlog every header failed that check, the fetch never ran, and the
    month opened empty. The node has to be resolved per click.

    This is a source check because the defect is in browser-only code with no
    Python surface: the endpoint it calls was working the whole time.
    """

    def _script(self):
        from pathlib import Path

        from django.conf import settings

        for base in settings.TEMPLATES[0]["DIRS"]:
            path = Path(base) / "home_page.html"
            if path.exists():
                return path.read_text(encoding="utf-8")
        raise AssertionError("home_page.html not found")

    def test_the_films_view_is_not_captured_once(self):
        body = self._script()
        assert "function filmsView()" in body, (
            "the lazy loader must resolve .act-view per click; a captured node "
            "goes stale the first time #live-activity is re-rendered"
        )
        assert "var view = document.querySelector('.act-view" not in body, (
            "caching the .act-view node is exactly the bug: it is detached "
            "after any live refresh and every containment check then fails"
        )

    def test_the_period_index_is_not_captured_once_either(self):
        """Same defect, same region: the index that drives the period selection
        lives inside #live-activity, so binding a listener to it directly left
        the whole sidebar dead after the first rating change."""
        body = self._script()
        assert "function idx()" in body, (
            "the period index must be resolved per use, not captured at load"
        )
        assert "index.addEventListener('click'" not in body, (
            "binding to the captured index node is the bug: the node is replaced "
            "on every live refresh"
        )

    def test_the_profile_slug_is_read_from_the_live_node(self):
        """The slug is read off that same node, so caching it strands the fetch
        URL on a detached element too."""
        body = self._script()
        assert "view && view.getAttribute('data-profile-slug')" in body
