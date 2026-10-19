"""The /logger page — the signed-in-only drag-to-rate batch-logging tool."""

import re

import pytest

from catalog.views import _collection_sort_name, _pick_unseen
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    LensFactory,
    UserFilmFactory,
)


@pytest.mark.django_db
class TestLoggerPage:
    def test_the_filter_renders_even_during_onboarding(self, member, member_client):
        # A member on the Logger always gets the "Show films from" filter
        # dropdown, at any onboarding state (here state 2, the welcome-toast
        # phase).
        member.onboarding_state = 2
        member.save(update_fields=["onboarding_state"])
        r = member_client.get("/logger/")
        assert r.status_code == 200
        body = r.content.decode()
        assert "data-lg-filter" in body  # filter dropdown present

    def test_the_cycle_button_is_gone(self, member_client):
        """ "Get N new films" dealt a fresh hand at random. With Load more and
        Show all beneath the grid, the pool is walked through rather than
        re-shuffled, and a button that threw away the screenful you were
        working on was the one control here that could lose your place."""
        body = member_client.get("/logger/").content.decode()

        assert "data-l2-refresh" not in body
        assert "new films" not in body
        assert "l2-refresh" not in body

    def test_logger_films_honors_large_n(self, member_client):
        # regression: /logger/films used to cap n at 12, so a batch bigger than
        # that silently came back short. It now honors up to 100.
        for _ in range(20):
            CollectionFilmFactory(film__poster_path="/p.jpg")
        r = member_client.get("/logger/films/?n=50", HTTP_X_REQUESTED_WITH="fetch")
        assert r.status_code == 200
        assert len(r.json()["films"]) == 20  # all available, not capped at 12

    def test_the_page_opens_straight_onto_its_tools(self, member, member_client):
        """The marketing hero is gone — both variants of it. /logger is a tool a
        member uses repeatedly, not a page that pitches at them, so it opens on
        the control bar. Nothing about it varies by how many films they've rated.
        """
        body = member_client.get("/logger/").content.decode()
        assert 'class="l2-bar"' in body
        for gone in (
            "More Ratings = Higher Score",
            "Quit watching movies",
            "Rate more films",
            "New here?",
            "Change the filter below",
        ):
            assert gone not in body

    def test_the_page_reads_the_same_at_any_rating_count(self, member, member_client):
        """It used to swap its whole header at ten ratings; it no longer does."""
        before = member_client.get("/logger/").content.decode()
        UserFilmFactory.create_batch(10, user=member)
        after = member_client.get("/logger/").content.decode()
        assert 'class="l2-bar"' in before and 'class="l2-bar"' in after

    def test_the_page_carries_all_three_modes(self, member, member_client):
        """One control, three equal segments, each naming a whole job this
        page does. It was briefly two levels — a job switch with the film
        source nested under it — but that hid logging a single film behind a
        second control.
        """
        body = member_client.get("/logger/").content.decode()
        for mode in ("batch", "edit", "single"):
            assert f'data-l2-mode-b="{mode}"' in body
        assert '<div class="l2-modes" data-l2-mode data-mode="batch"' in body
        # batch is what the page opens on, and the only one pressed.
        # Counted on the BUTTON attribute, not the bare string — the inline
        # stylesheet carries an [aria-pressed="true"] selector of its own.
        assert 'data-l2-mode-b="batch" aria-pressed="true"' in body
        assert len(re.findall(r'data-l2-mode-b="\w+" aria-pressed="true"', body)) == 1

    def test_the_mode_labels_say_what_each_one_does(self, member_client):
        """They are spelled out rather than abbreviated: the control is the
        only place the page explains itself."""
        body = member_client.get("/logger/").content.decode()
        assert "Batch Log Films from CineBrats Canon" in body
        assert "Batch Edit Films You&rsquo;ve Already Seen" in body
        assert "Log a Single Film" in body

    def test_includes_film_modal_overlay_css(self, member, member_client):
        # Regression: the Logger tiles open the shared film modal, which only
        # renders as a centered overlay when _film_modal_css.html is included.
        # Without it the modal lays out inline (position:static) and clicking a
        # film "does nothing" visibly.
        body = member_client.get("/logger/").content.decode()
        assert ".modal{position:fixed" in body  # overlay styles present
        assert 'id="film-modal"' in body  # modal markup present

    def test_mobile_rating_slider_has_enlarged_touch_target(self, member_client):
        # Regression: the native range input was only 6px tall, so its draggable
        # hit area was near-impossible on touch. The mobile block grows the input
        # box to 40px (collapsed by negative margins so the visible track stays 6px)
        # and sets touch-action:none so a drag rates instead of scrolling.
        body = member_client.get("/logger/").content.decode()
        assert ".l2-slider{display:block;height:40px" in body  # enlarged hit box
        assert "touch-action:none" in body  # drag sets rating, doesn't scroll

    def test_lists_dropdown_orders_spine_then_anchors_then_alpha(self, member_client):
        lens = LensFactory(slug="lists", name="Lists")
        CollectionFactory(
            lens=lens, name="Greatest Cult Films", slug="greatest-cult-films"
        )
        CollectionFactory(
            lens=lens,
            name="Greatest Animated Films",
            slug="the-greatest-animated-films",
        )
        CollectionFactory(
            lens=lens,
            name="Greatest Films of the 21st Century (So Far)",
            slug="greatest-films-of-the-21st-century-so-far",
        )
        CollectionFactory(
            lens=lens,
            name="Beyond 250: The Rest of the Greatest Films of All-Time",
            slug="beyond-250-the-rest-of-the-greatest-films-of-all-t",
        )
        CollectionFactory(
            lens=lens,
            name="Greatest Films of All Time",
            slug="the-greatest-films-of-all-time",
            is_spine=True,
        )
        groups = member_client.get("/logger/").context["filter_lens_groups"]
        lists = next(g for g in groups if g["lens"] == "Lists")["items"]
        names = [i["name"] for i in lists]
        # spine first, then the two editorial anchors, then the rest alphabetical
        assert names[:3] == [
            "Greatest Films of All Time",
            "Beyond 250: The Rest of the Greatest Films of All-Time",
            "Greatest Films of the 21st Century (So Far)",
        ]
        assert names[3:] == ["Greatest Animated Films", "Greatest Cult Films"]
        assert (
            lists[0]["spine"] is True and lists[1]["spine"] is False
        )  # star only on spine

    def test_auteur_dropdown_sorts_by_last_name(self, member, member_client):
        auteurs = LensFactory(slug="auteurs", name="Auteurs")
        # deliberately out of last-name order by FIRST name (Agnès < Akira < Yasujirō)
        for full in ("Yasujirō Ozu", "Agnès Varda", "Akira Kurosawa"):
            CollectionFilmFactory(
                collection=CollectionFactory(lens=auteurs, name=full),
                film__poster_path="/p.jpg",
            )
        groups = member_client.get("/logger/").context["filter_lens_groups"]
        names = [
            i["name"] for g in groups if g["lens"] == "Auteurs" for i in g["items"]
        ]
        # ordered by last name: Kurosawa, Ozu, Varda
        assert names == ["Akira Kurosawa", "Yasujirō Ozu", "Agnès Varda"]


@pytest.mark.django_db
class TestCollectionSortName:
    def test_auteur_uses_last_name_others_use_full_name(self):
        assert _collection_sort_name("Akira Kurosawa", "auteurs") == "kurosawa"
        assert (
            _collection_sort_name("French New Wave", "movements") == "french new wave"
        )
        assert _collection_sort_name("Joel and Ethan Coen", "auteurs") == "coen"


@pytest.mark.django_db
class TestPickUnseen:
    """The server-side exclusion contract the pool relies on. The client tracks
    every film shown this session and passes them all as `exclude`, so the pool
    never repeats a film until reload — this locks the server end of that."""

    def _canon_film(self):
        # Only Collection members with a poster are eligible for the pool.
        return CollectionFilmFactory(film__poster_path="/p.jpg").film

    def test_excluded_ids_are_never_returned(self, member):
        films = [self._canon_film() for _ in range(6)]
        excluded = {films[0].id, films[1].id}
        picked = {f.id for f in _pick_unseen(member, 10, None, list(excluded))}
        assert not (picked & excluded)  # honors the full exclude history
        assert picked  # and still returns the rest

    def test_seen_films_are_never_returned(self, member):
        seen = self._canon_film()
        UserFilmFactory(user=member, film=seen)
        unseen = self._canon_film()
        picked = {f.id for f in _pick_unseen(member, 10)}
        assert seen.id not in picked
        assert unseen.id in picked

    def test_films_without_a_poster_are_skipped(self, member):
        no_poster = CollectionFilmFactory(film__poster_path="").film
        ok = self._canon_film()
        picked = {f.id for f in _pick_unseen(member, 10)}
        assert no_poster.id not in picked
        assert ok.id in picked


@pytest.mark.django_db
class TestExhaustedDropdownData:
    """The Logger dropdown crosses out collections the user has exhausted. The
    server provides the starting per-collection unseen count + each film's
    collection ids so the client can deplete them as films are logged/dismissed."""

    def test_collection_remaining_counts_unseen_only(self, member, member_client):
        lens = LensFactory(slug="lists", name="Lists")
        col = CollectionFactory(lens=lens, name="Noirs")
        seen = CollectionFilmFactory(collection=col, film__poster_path="/p.jpg").film
        CollectionFilmFactory(collection=col, film__poster_path="/p.jpg")  # unseen
        UserFilmFactory(user=member, film=seen)
        ctx = member_client.get("/logger/").context
        # 2 films in the collection, 1 seen -> 1 remaining
        assert ctx["collection_remaining"][col.id] == 1

    def test_fully_seen_collection_is_zero(self, member, member_client):
        lens = LensFactory(slug="lists", name="Lists")
        col = CollectionFactory(lens=lens, name="Done")
        cf = CollectionFilmFactory(collection=col, film__poster_path="/p.jpg")
        UserFilmFactory(user=member, film=cf.film)
        ctx = member_client.get("/logger/").context
        assert ctx["collection_remaining"][col.id] == 0  # exhausted at load

    def test_pool_films_carry_collection_ids(self, member, member_client):
        lens = LensFactory(slug="lists", name="Lists")
        col = CollectionFactory(lens=lens, name="Noirs")
        CollectionFilmFactory(collection=col, film__poster_path="/p.jpg")
        pool = member_client.get("/logger/").context["pool_films"]
        assert pool  # a poster-bearing member is eligible
        assert col.id in pool[0]["collection_ids"]


@pytest.mark.django_db
class TestTheBatchGridPagesItself:
    """The grid used to make a member answer "how many films?" before they
    could log anything. It shows one batch and offers Load more, the same
    control the editor uses a few rows down the page.
    """

    def test_the_count_control_is_gone(self, member_client):
        html = member_client.get("/logger/").content.decode()

        for gone in ("data-lg-count", "data-cnt-opt", "# of films"):
            assert gone not in html, f"{gone} came back"

    def test_the_button_says_how_many_are_left(self, member_client):
        """A count is the difference between "a few more" and "a thousand
        more" — the member cannot see the pool, only the screenful of it."""
        for _ in range(30):
            CollectionFilmFactory(film__poster_path="/p.jpg")

        html = member_client.get("/logger/").content.decode()

        # 30 in the pool, 25 in the batch.
        assert "setMore(5);" in html

    def test_the_endpoint_says_what_is_left_after_the_batch_it_returned(
        self, member_client
    ):
        for _ in range(30):
            CollectionFilmFactory(film__poster_path="/p.jpg")

        body = member_client.get(
            "/logger/films/?n=25", HTTP_X_REQUESTED_WITH="fetch"
        ).json()

        assert len(body["films"]) == 25
        assert body["remaining"] == 5

    def test_nothing_left_means_no_button(self, member_client):
        for _ in range(3):
            CollectionFilmFactory(film__poster_path="/p.jpg")

        html = member_client.get("/logger/").content.decode()

        assert "setMore(0);" in html

    def test_the_grid_offers_the_same_load_more_the_editor_does(self, member_client):
        html = member_client.get("/logger/").content.decode()

        assert "data-l2-more" in html
        # ONE button definition, shared by both lists.
        assert 'class="l2-more"' in html
        assert ".l2-more[hidden]{display:none}" in html

    def test_a_batch_is_the_view_s_own_pool_size(self, member_client):
        """The page's batch size and the JS's are the same number, or Load
        more would hide itself on a full first batch (or never hide)."""
        from catalog.views import LoggerView

        html = member_client.get("/logger/").content.decode()

        assert f"var SHOW_N = {LoggerView.POOL};" in html
        assert LoggerView.POOL == 25


class TestTheBatchGridCanShowTheWholePool:
    """The grid's own Show all — the same second answer the editor offers."""

    def _pool(self, n, tag):
        lens = LensFactory(name=f"Lists {tag}", slug=f"lists-{tag}")
        coll = CollectionFactory(name=f"Big {tag}", lens=lens)
        for _ in range(n):
            CollectionFilmFactory(collection=coll, film__poster_path="/p.jpg")

    def test_all_lifts_the_per_request_ceiling(self, member_client):
        self._pool(120, "showall")

        j = member_client.get("/logger/films/", {"n": 1, "all": "1"}).json()

        assert len(j["films"]) >= 120

    def test_without_all_one_request_is_still_capped(self, member_client):
        self._pool(120, "capped")

        j = member_client.get("/logger/films/", {"n": 9999}).json()

        assert len(j["films"]) == 100
