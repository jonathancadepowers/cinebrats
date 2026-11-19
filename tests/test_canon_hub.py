"""The rebuilt /canon/: the public hub that says what CineBrats is, states the
canon's true size, and puts every collection one plain link away."""

import datetime
import json
import re

import pytest
from django.test import Client
from django.urls import reverse

from catalog.models import WatchGuide
from scoring.models import UserScore
from scoring.scoring import bump_canon_version
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db

HUB = reverse("canon")


def _film(title, year, **kw):
    return FilmFactory(title=title, release_date=datetime.date(year, 1, 1), **kw)


@pytest.fixture
def canon(db):
    lenses = {
        slug: LensFactory(slug=slug, name=name)
        for slug, name in (
            ("lists", "Lists"),
            ("movements", "Movements"),
            ("auteurs", "Auteurs"),
        )
    }
    spine = CollectionFactory(
        lens=lenses["lists"], name="Greatest 250 Films of All Time", is_spine=True
    )
    docs = CollectionFactory(lens=lenses["lists"], name="Greatest Documentaries")
    wave = CollectionFactory(lens=lenses["movements"], name="French New Wave")
    varda = CollectionFactory(lens=lenses["auteurs"], name="Agnès Varda")
    ozu = CollectionFactory(lens=lenses["auteurs"], name="Yasujirō Ozu")

    blows = _film(
        "The 400 Blows", 1959, director="François Truffaut", backdrops=["/blows.jpg"]
    )
    cleo = _film(
        "Cléo from 5 to 7", 1962, director="Agnès Varda", backdrops=["/cleo.jpg"]
    )
    story = _film("Tokyo Story", 1953, director="Yasujirō Ozu")
    fargo = _film(
        "Fargo", 1996, director="Joel Coen, Ethan Coen", backdrops=["/fargo.jpg"]
    )
    for col, films in (
        (spine, (blows, cleo, story, fargo)),
        (docs, (cleo,)),
        (wave, (blows, cleo)),
        (varda, (cleo,)),
        (ozu, (story,)),
    ):
        for film in films:
            CollectionFilmFactory(collection=col, film=film)
    # A film a member logged that is in NO collection: held, but not canon.
    _film("Some Home Movie", 2020, director="Nobody Famous", backdrops=["/home.jpg"])
    point = [{"lead": "It rewrote the rules.", "text": "And everyone noticed."}]
    for film in (blows, cleo, fargo):
        WatchGuide.objects.create(film=film, case=point * 5, briefing=point * 5)
    bump_canon_version()
    return {
        "spine": spine,
        "docs": docs,
        "wave": wave,
        "varda": varda,
        "ozu": ozu,
        "films": {"blows": blows, "cleo": cleo, "story": story, "fargo": fargo},
    }


def _html(client=None):
    r = (client or Client()).get(HUB)
    assert r.status_code == 200
    return r.content.decode()


def _nums(html):
    return dict(
        re.findall(r'<div class="hub-num"><dt>([^<]*)</dt><dd>([^<]*)</dd></div>', html)
    )


def _card_names(html):
    return re.findall(r'<span class="hub-card__n">([^<]*)</span>', html)


def _film_rows(html):
    """The film pages the featured row links to, in order."""
    return re.findall(r'<a class="hub-guide" href="(/f/\d+/)"', html)


def _chips(html):
    """The opening's chips, in order, as ``(href, label)``."""
    row = html[html.index('class="hub-hero__do"') : html.index('<dl class="hub-nums"')]
    return [
        (
            href,
            re.sub(r"\s+", " ", re.sub(r"<svg.*?</svg>", "", body, flags=re.S)).strip(),
        )
        for href, body in re.findall(
            r'<a class="hub-btn" href="([^"]*)"[^>]*>(.*?)</a>', row, re.S
        )
    ]


class TestTheOpeningChips:
    def test_a_stranger_gets_three_and_where_each_leads(self, canon):
        assert _chips(_html()) == [
            (reverse("home"), "What is CineBrats?"),
            (reverse("watch_guide_random"), "Recommend a Movie"),
            (reverse("home"), "Sign Up (100% Free)"),
        ]

    def test_they_are_one_style_square_cornered_each_with_an_icon(self, canon):
        html = _html()
        row = html[
            html.index('class="hub-hero__do"') : html.index('<dl class="hub-nums"')
        ]
        chips = re.findall(r'<a class="([^"]*)"[^>]*>(.*?)</a>', row, re.S)
        assert len(chips) == 3
        assert {cls for cls, _body in chips} == {"hub-btn"}  # no variant among them
        assert all(body.count("<svg") == 1 for _cls, body in chips)
        rule = re.search(r"\.hub-btn\{[^}]*\}", html).group(0)
        assert "border-radius:0" in rule

    def test_a_member_is_not_asked_to_sign_up_or_what_the_site_is(self, canon):
        member = Client()
        member.force_login(UserFactory())
        html = _html(member)
        assert [label for _href, label in _chips(html)] == [
            "Recommend a Movie",
            "See your progress",
        ]
        assert 'class="hub-score"' not in html
        assert 'class="hub-score"' in _html()

    def test_a_search_engine_is_told_not_to_follow_the_random_one(self, canon):
        html = _html()
        link = re.search(
            rf'<a class="hub-btn" href="{reverse("watch_guide_random")}"[^>]*>', html
        )
        assert 'rel="nofollow"' in link.group(0)


class TestRecommendAMovie:
    """/f/random/ sends you to some canon film's Watch Guide."""

    def test_it_lands_on_a_canon_films_page(self, canon):
        pages = {f"/f/{f.tmdb_id}/" for f in canon["films"].values()}
        seen = set()
        for _ in range(12):
            r = Client().get(reverse("watch_guide_random"))
            assert r.status_code == 302
            assert (
                r["Location"] in pages
            )  # never the home movie, which is in no collection
            seen.add(r["Location"])
        assert len(seen) > 1  # not the same film every time

    def test_the_answer_is_never_stored(self, canon):
        r = Client().get(reverse("watch_guide_random"))
        assert "no-store" in r["Cache-Control"]

    def test_it_works_for_a_returning_member_who_is_logged_out(self, canon):
        client = Client()
        client.cookies["cb_member"] = "true"
        r = client.get(reverse("watch_guide_random"), HTTP_ACCEPT="text/html")
        assert r.status_code == 302
        assert r["Location"].startswith("/f/")

    def test_an_empty_canon_sends_you_to_the_canon_page(self, db):
        bump_canon_version()
        r = Client().get(reverse("watch_guide_random"))
        assert r.status_code == 302
        assert r["Location"] == reverse("canon")

    def test_its_address_is_not_mistaken_for_a_film(self, canon):
        assert reverse("watch_guide_random") == "/f/random/"


class TestTheCollectionSections:
    def test_each_says_plainly_what_the_collection_type_is(self, canon):
        html = _html()
        intros = dict(
            re.findall(
                r'<section class="hub-sec" id="([a-z-]+)" data-hub-sec>.*?'
                r'<p class="hub-sec__intro">([^<]*)</p>',
                html,
                re.S,
            )
        )
        assert intros == {
            "lists": "A List gathers films that share a distinction: a place on the great critics&rsquo; polls, a major award, or the best of one kind of film.",
            "movements": "A Movement is a group of films made in the same place and period that share a style or a set of ideas.",
            "auteurs": "An Auteur is a director with a style of their own. Each collection holds that director&rsquo;s essential films.",
        }

    def test_every_section_description_runs_the_full_width(self, canon):
        rule = re.search(r"\.hub-sec__intro\{[^}]*\}", _html()).group(0)
        assert "max-width" not in rule

    def test_the_guides_section_is_called_film_guides_and_says_what_a_guide_holds(
        self, canon
    ):
        html = _html()
        sec = html[html.index('<section class="hub-sec" id="watch-guides">') :]
        head = re.search(r'<h2 class="hub-sec__h">(.*?)</h2>', sec, re.S).group(1)
        assert re.sub(r"<svg.*?</svg>", "", head, flags=re.S).strip() == "Film Guides"
        intro = re.search(r'<p class="hub-sec__intro">([^<]*)</p>', sec).group(1)
        assert intro == (
            "Every film in the canon has a guide: why it&rsquo;s worth your time, "
            "what to know before you press play, and what others made of it once "
            "you&rsquo;ve watched."
        )
        # The draw is fresh on every load; the page does not say so.
        assert "fresh" not in intro and "random" not in intro
        assert '<a class="hub-jump__s" href="#watch-guides">Film Guides</a>' in html

    def test_a_featured_guide_names_its_year_and_director_parted_by_a_dot(self, canon):
        html = _html()
        sec = html[html.index('<section class="hub-sec" id="watch-guides">') :]
        assert re.search(
            r'<span class="hub-guide__y">1996<span class="hub-guide__dot" aria-hidden="true"></span>'
            r'<span class="hub-guide__by">Joel Coen &amp; Ethan Coen</span></span>',
            sec,
        )
        rule = re.search(r"\.hub-guide__dot\{[^}]*\}", html).group(0)
        assert "border-radius:50%" in rule and "background:var(--ink)" in rule

    def test_with_no_range_the_decade_strip_reaches_the_right_edge(self, canon):
        # The range and its Clear sit in one holder that is itself hidden
        # until there is a range, so at rest nothing (not even a gap) stands
        # between the strip and the box's right edge.
        html = _html()
        assert '<span class="hub-era__out" data-hub-era-out hidden>' in html
        assert ".hub-era__out[hidden]{display:none}" in html
        assert "out.hidden = open;" in html

    def test_the_heading_icons_are_drawn_in_black(self, canon):
        rule = re.search(r"\.hub-sec__h svg\{[^}]*\}", _html()).group(0)
        assert "stroke:var(--ink)" in rule
        assert "var(--accent)" not in rule

    def test_each_heading_starts_with_an_icon(self, canon):
        html = _html()
        heads = re.findall(r'<h2 class="hub-sec__h">(.*?)</h2>', html, re.S)
        assert len(heads) == 4  # three Lenses and the featured guides
        for head in heads:
            assert head.lstrip().startswith("<svg")

    def test_every_card_has_the_same_style_whatever_its_type(self, canon):
        html = _html()
        # The page's own style block: the one that styles its cards.
        start = html.rindex("<style>", 0, html.index(".hub-card{"))
        style = html[start : html.index("</style>", start)]
        for gone in (
            "hub-card--lists{",
            "hub-card--auteurs{",
            "hub-card--lead",
            "hub-grid--dense",
            "#7f8089",
            "#5f5a51",
        ):
            assert gone not in style
        assert "hub-card--lead" not in html
        rule = re.search(r"\.hub-card\{[^}]*\}", style).group(0)
        assert "background:var(--panel)" in rule

    def test_a_section_shows_two_rows_and_says_how_many_more_it_holds(self, canon):
        lens = canon["varda"].lens
        for i in range(8):
            CollectionFactory(lens=lens, name=f"Director {i}")
        bump_canon_version()
        html = _html()
        auteurs = html[html.index('id="auteurs"') : html.index('id="watch-guides"')]
        assert '<div class="hub-grid is-capped">' in auteurs
        button = re.search(
            r"<button[^>]*data-hub-more[^>]*>(.*?)</button>", auteurs, re.S
        )
        assert re.search(r"\b4 more\b", button.group(1))  # 10 Auteurs, 6 shown
        assert 'aria-expanded="false"' in button.group(0)
        # Every card is still in the page, for a search engine and the filter.
        assert auteurs.count('class="hub-card ') == 10
        assert ".hub-grid.is-capped > .hub-card:nth-child(n+7){display:none}" in html

    def test_a_section_of_six_or_fewer_has_no_button(self, canon):
        html = _html()
        movements = html[html.index('id="movements"') : html.index('id="auteurs"')]
        assert "data-hub-more" not in movements
        assert "is-capped" not in movements


class TestTheSearchAndFilterBar:
    """One box: a segmented control of the sections and a search field on the
    top row; under them a strip of every decade, pressed to choose a range,
    with the range said in words and a Clear."""

    def _bar(self, html):
        start = html.index('<div class="hub-bar" id="collections">')
        return html[start : html.index('<section class="hub-sec"', start)]

    def test_the_sections_and_the_search_share_the_top_row(self, canon):
        bar = self._bar(_html())
        top = bar[bar.index('class="hub-bar__top"') : bar.index('class="hub-era"')]
        jump = top[top.index('class="hub-jump"') : top.index('class="hub-find"')]
        assert re.findall(r'<a class="hub-jump__s" href="#([a-z-]+)">', jump) == [
            "lists",
            "movements",
            "auteurs",
            "watch-guides",
        ]
        find = top[top.index('class="hub-find"') :]
        assert find.index("<svg") < find.index("<input")
        # No key hint in the field: it was tried and removed.
        assert "<kbd" not in find and "hub-find__key" not in _html()
        assert 'placeholder="Find a collection or a film"' in find

    def test_every_decade_the_canon_touches_is_a_button_in_one_strip(self, canon):
        bar = self._bar(_html())
        era = bar[bar.index('class="hub-era"') :]
        assert era.index(">Released<") < era.index('class="hub-era__strip"')
        decades = re.findall(
            r'<button type="button" class="hub-era__d" data-hub-decade="(\d+)" aria-pressed="false">(\d+s)</button>',
            era,
        )
        # The test canon runs 1953-1996.
        assert decades == [(str(d), f"{d}s") for d in range(1950, 2000, 10)]
        assert "<select" not in bar

    def test_the_range_is_said_in_words_with_a_way_to_clear_it(self, canon):
        bar = self._bar(_html())
        assert (
            '<span class="hub-era__sum" data-hub-era-sum aria-live="polite" hidden></span>'
            in bar
        )
        assert (
            '<button type="button" class="hub-clear" data-hub-clear hidden>Clear</button>'
            in bar
        )

    def test_pressing_two_decades_chooses_the_range_between_them(self, canon):
        html = _html()
        # The first press starts a range of one decade; the second sets its
        # other end, in either direction; a third starts again.
        assert "if (anchor === null) { lo = hi = d; anchor = d; }" in html
        assert (
            "else { lo = Math.min(anchor, d); hi = Math.max(anchor, d); anchor = null; }"
            in html
        )

    def test_slash_puts_the_cursor_in_the_search_field(self, canon):
        html = _html()
        assert "e.key === '/'" in html
        assert "input.focus()" in html

    def test_the_bar_is_one_box(self, canon):
        html = _html()
        rule = re.search(r"\.hub-bar\{[^}]*\}", html).group(0)
        assert (
            "background:var(--panel)" in rule
            and "border:1px solid var(--faint)" in rule
        )

    def test_things_toggled_by_the_hidden_attribute_have_their_own_rule(self, canon):
        html = _html()
        for rule in (
            ".hub-era__sum[hidden]{display:none}",
            ".hub-clear[hidden]{display:none}",
        ):
            assert rule in html


def _score(total, **user):
    return UserScore.objects.create(user=UserFactory(**user), total_score=total)


class TestTheScoreInvitation:
    """The foot of the page: a dark panel showing a real member's Cinephilia
    Score, changing at an uneven pace, beside the question and the way in."""

    def _box(self, html):
        return re.search(
            r'<aside class="hub-score" id="join">(.*?)</aside>', html, re.S
        ).group(1)

    def test_it_asks_the_question_says_what_the_score_is_and_offers_the_wizard(
        self, canon
    ):
        box = self._box(_html())
        assert '<h2 class="hub-score__h">What’s your Cinephilia Score?</h2>' in box
        assert (
            '<p class="hub-score__p">One number for how much of the canon you’ve seen, '
            "weighted toward the films that matter most.</p>" in box
        )
        assert f'<a class="hub-score__b" href="{reverse("home")}"' in box
        assert "Find out" in box
        assert "data-open-signin" in box

    def test_the_figures_are_real_members_scores_and_only_public_ones(self, canon):
        public = ["812.40", "96.07", "300.50", "41.25", "1004.00"]
        for total in public:
            _score(total)
        _score("455.00", profile_private=True)  # a private profile's score stays out
        _score("0.00")  # nobody's starting score is worth showing
        html = _html()
        data = json.loads(
            re.search(
                r'<script id="hub-scores" type="application/json">(.*?)</script>',
                html,
                re.S,
            ).group(1)
        )
        assert sorted(data["scores"]) == sorted(float(t) for t in public)
        assert data["max"] > 0
        # The panel opens on one of them, formatted as every score is.
        box = self._box(html)
        shown = re.search(
            r'<b class="hub-score__n" data-hub-score-n>([^<]*)</b>', box
        ).group(1)
        assert shown in ("812.40", "96.07", "300.50", "41.25", "1,004.00")

    def test_with_too_few_members_it_falls_back_to_figures_across_the_canon(
        self, canon
    ):
        data = json.loads(
            re.search(
                r'<script id="hub-scores" type="application/json">(.*?)</script>',
                _html(),
                re.S,
            ).group(1)
        )
        assert data["scores"] == []
        assert "BANDS" in _html()  # the homepage's spread of invented figures

    def test_it_changes_at_an_uneven_pace_and_holds_still_for_reduced_motion(
        self, canon
    ):
        html = _html()
        assert "setTimeout(beat, 2200 + Math.random() * 3800)" in html
        assert "prefers-reduced-motion:reduce" in html

    def test_the_bar_fills_to_the_scores_share_of_the_canon(self, canon):
        _score("100.00")
        box = self._box(_html())
        assert re.search(
            r'<span class="hub-score__fill" data-hub-score-fill style="width:[\d.]+%"></span>',
            box,
        )

    def test_label_number_and_bar_sit_close_together_centred_as_one_group(self, canon):
        html = _html()
        show = re.search(r"\.hub-score__show\{[^}]*\}", html).group(0)
        assert "justify-content:center" in show and "gap:0" in show
        assert "margin:0 0 .7rem" in re.search(
            r"\.hub-score__lbl\{[^}]*\}", html
        ).group(0)
        assert "margin:1.1rem 0 0" in re.search(
            r"\.hub-score__bar\{[^}]*\}", html
        ).group(0)

    def test_the_question_side_is_held_close_and_centred_too(self, canon):
        html = _html()
        say = re.search(r"\.hub-score__say\{[^}]*\}", html).group(0)
        assert "justify-content:center" in say
        for cls, margin in (
            ("p", "margin:.55rem 0 0"),
            ("b", "margin:1.1rem 0 0"),
            ("in", "margin:.7rem 0 0"),
        ):
            rule = re.search(rf"\.hub-score__{cls}\{{[^}}]*\}}", html).group(0)
            assert margin in rule

    def test_the_changing_panel_is_hidden_from_screen_readers(self, canon):
        box = self._box(_html())
        assert '<div class="hub-score__show" aria-hidden="true">' in box


class TestTheNumbersAreTheCanons:
    def test_they_count_canon_films_not_every_film_we_hold(self, canon):
        nums = _nums(_html())
        assert nums["Films"] == "4"  # the home movie is not in the canon
        assert nums["Collections"] == "5"
        # A plain hyphen: in the band's tight, heavy setting an en dash ran
        # into the digits on either side.
        assert nums["Years covered"] == "1953-1996"

    def test_directors_are_people_so_a_pair_counts_as_two(self, canon):
        # Truffaut, Varda, Ozu, and the two Coens.
        assert _nums(_html())["Directors"] == "5"


class TestTheCollections:
    def test_they_are_grouped_by_lens_lists_first(self, canon):
        html = _html()
        assert re.findall(
            r'<section class="hub-sec" id="([a-z-]+)" data-hub-sec>', html
        ) == [
            "lists",
            "movements",
            "auteurs",
        ]

    def test_the_greatest_250_leads_and_the_rest_follow_by_name(self, canon):
        html = _html()
        names = re.findall(r'<span class="hub-card__n">([^<]*)</span>', html)
        assert names == [
            "Greatest 250 Films of All Time",
            "Greatest Documentaries",
            "French New Wave",
            "Yasujirō Ozu",  # a person sorts by surname: Ozu before Varda
            "Agnès Varda",
        ]
        first = re.search(r'<a class="hub-card [^"]*" href="([^"]*)"', html)
        assert first.group(1) == f"/c/{canon['spine'].slug}/"

    def test_every_card_is_a_plain_link_to_the_collections_page(self, canon):
        html = _html()
        for key in ("spine", "docs", "wave", "varda", "ozu"):
            assert f'href="/c/{canon[key].slug}/"' in html

    def test_the_order_is_the_same_on_every_visit(self, canon):
        assert _card_names(_html()) == _card_names(_html())

    @staticmethod
    def _stills(html):
        """Each card's name mapped to the still it shows ("" for none)."""
        out = {}
        for img, name in re.findall(
            r'<span class="hub-card__img">(.*?)</span>\s*<span class="hub-card__txt">\s*'
            r'<span class="hub-card__n">([^<]*)</span>',
            html,
            re.S,
        ):
            found = re.search(r"(/[a-z]+\.jpg)", img)
            out[name] = found.group(1) if found else ""
        return out

    def test_a_card_shows_a_still_from_one_of_its_own_films(self, canon):
        html = _html()
        stills = self._stills(html)
        assert stills["Agnès Varda"] == "/cleo.jpg"
        # Tokyo Story has no still, and it is Ozu's only film here.
        assert stills["Yasujirō Ozu"] == ""
        # Never a film outside the canon.
        assert "/home.jpg" not in html

    def test_a_card_passes_over_a_still_an_earlier_card_already_shows(self, canon):
        """Cléo is in four collections, so it is the most valuable film and
        the Greatest 250's pick. The French New Wave holds it too, and has
        another film to show instead."""
        stills = self._stills(_html())
        assert stills["Greatest 250 Films of All Time"] == "/cleo.jpg"
        assert stills["French New Wave"] == "/blows.jpg"

    def test_a_card_says_how_many_films_and_which_years(self, canon):
        assert re.search(
            r"French New Wave</span>\s*<span class=\"hub-card__m\">2 films &middot; 1959–1962",
            _html(),
        )


class TestWaysIn:
    def test_the_opening_is_words_and_numbers_with_no_stills(self, canon):
        """The top of the page is type alone: the tag, the title, the line
        under it, what CineBrats is, and the two ways on. The wall of stills
        that used to sit beside it is gone."""
        html = _html()
        assert "hub-wall" not in html
        opening = html[
            html.index('<section class="hub-hero') : html.index('<dl class="hub-nums"')
        ]
        assert "<img" not in opening
        assert '<span class="pagetag">Film lovers are sick people</span>' in opening
        assert re.search(
            r'<h1 class="hub-title">\s*The CineBrats\s*<br>\s*Film Canon\s*</h1>',
            opening,
        )
        assert "obsessively curated, quantified, and organized." in opening
        assert [label for _href, label in _chips(html)] == [
            "What is CineBrats?",
            "Recommend a Movie",
            "Sign Up (100% Free)",
        ]

    def test_the_page_goes_from_its_buttons_straight_to_the_numbers_and_the_canon(
        self, canon
    ):
        """It once carried a sentence on what CineBrats is and three "how it
        works" statements under the numbers. Both are gone: the title, the
        tagline and the canon itself do that job."""
        html = _html()
        for gone in (
            "hub-what",
            "hub-how",
            "A canon, organized",
            "is a map of the films",
        ):
            assert gone not in html
        assert html.index('class="hub-hero__do"') < html.index('<dl class="hub-nums"')
        assert html.index('<dl class="hub-nums"') < html.index('class="hub-bar"')

    def test_the_featured_guides_link_to_film_pages(self, canon):
        html = _html()
        guides = _film_rows(html)
        with_stills = {
            f"/f/{canon['films'][k].tmdb_id}/" for k in ("blows", "cleo", "fargo")
        }
        assert set(guides) == with_stills
        assert len(guides) == len(set(guides))
        assert "It rewrote the rules." in html

    def test_the_featured_row_is_drawn_fresh_on_every_load(self, canon):
        # Three films with stills and a guide, so every load shows all three;
        # a fresh draw shows up as a different order.
        orders = {tuple(_film_rows(_html())) for _ in range(30)}
        assert len(orders) > 1

    def test_search_knows_every_collection_and_where_it_lives(self, canon):
        html = _html()
        data = json.loads(
            re.search(
                r'<script id="hub-search" type="application/json">(.*?)</script>',
                html,
                re.S,
            ).group(1)
        )
        assert {c["name"] for c in data} == {
            "Greatest 250 Films of All Time",
            "Greatest Documentaries",
            "French New Wave",
            "Agnès Varda",
            "Yasujirō Ozu",
        }
        assert all(c["url"].startswith("/c/") for c in data)

    def test_search_has_the_shared_result_row_for_a_stranger_and_once_for_a_member(
        self, canon
    ):
        # The base template loads it for members only; without it a visitor's
        # search drew nothing at all.
        assert _html().count("window.CBRow = (function") == 1
        member = Client()
        member.force_login(UserFactory())
        assert _html(member).count("window.CBRow = (function") == 1

    def test_a_film_found_by_search_carries_its_page_address(self, canon):
        films = Client().get(reverse("canon_search") + "?q=fargo").json()["films"]
        assert films[0]["url"] == f"/f/{canon['films']['fargo'].tmdb_id}/"
        assert films[0]["director"] == "Joel Coen, Ethan Coen"


class TestThePage:
    def test_one_main_heading_and_the_canons_own_address_to_index(self, canon):
        html = _html()
        assert len(re.findall(r"<h1[ >]", html)) == 1
        assert '<link rel="canonical" href="http://testserver/canon/">' in html
        ld = json.loads(
            re.search(r'application/ld\+json">(.*?)</script>', html, re.S).group(1)
        )
        assert ld["mainEntity"]["numberOfItems"] == 5

    def test_nothing_on_it_is_about_the_reader(self, canon):
        user = UserFactory()
        member = Client()
        member.force_login(user)
        html = _html(member)
        # The hub's own markup, from its hero to its last section.
        own = html[
            html.index('<section class="hub-hero') : html.index('id="hub-search"')
        ]
        for marker in ("Your Rating", "My % Complete", "data-film", user.profile_slug):
            assert marker not in own

    def test_things_toggled_by_the_hidden_attribute_have_their_own_rule(self, canon):
        # A class that sets display beats a bare hidden attribute.
        html = _html()
        for rule in (
            ".hub-card[hidden]{display:none}",
            ".hub-sec[hidden]{display:none}",
            ".hub-res[hidden]{display:none}",
            ".hub-clear[hidden]{display:none}",
        ):
            assert rule in html

    def test_every_still_is_black_and_white_until_it_is_pointed_at(self, canon):
        html = _html()
        # Both kinds of still: a collection's card and a featured guide.
        # Colour comes back on hover, and on keyboard focus.
        assert ".hub-card__img img,.hub-guide__img img{filter:grayscale(1)" in html
        for trigger in (".hub-card", ".hub-guide"):
            assert f"{trigger}:hover img" in html
            assert f"{trigger}:focus-visible img" in html

    def test_the_tmdb_credit_is_on_the_page(self, canon):
        assert "not endorsed, certified, or otherwise approved by TMDB" in _html()

    def test_an_empty_canon_still_renders(self, db):
        bump_canon_version()
        html = _html()
        assert '<h1 class="hub-title">' in html
        assert 'class="hub-guides"' not in html
