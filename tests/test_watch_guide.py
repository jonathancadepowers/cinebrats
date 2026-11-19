"""The Watch Guide: one page per canon film, mounted by the member page's
drill-in at ``#/f/<tmdb_id>``. Only the frame exists so far."""

import pytest
from django.urls import reverse

from tests.factories import CollectionFilmFactory, FilmFactory, UserFactory

pytestmark = pytest.mark.django_db


def _canon_film(**kw):
    film = FilmFactory(**kw)
    CollectionFilmFactory(film=film)
    return film


def _url(tmdb_id):
    return reverse("watch_guide_fragment", args=[tmdb_id])


class TestTheFragment:
    def test_a_canon_film_gets_the_guide_frame(self, client):
        client.force_login(UserFactory())
        film = _canon_film(title="Stranger Than Paradise")

        data = client.get(_url(film.tmdb_id)).json()

        assert data["ok"] is True
        assert data["title"] == "Stranger Than Paradise"
        assert data["tmdb_id"] == film.tmdb_id
        assert "CineBrats Watch Guide" in data["html"]
        assert '<h1 class="coll__title">Stranger Than Paradise</h1>' in data["html"]
        assert data["html"].count('<div class="cmeta') == 6

    def test_a_film_outside_the_canon_has_no_guide(self, client):
        client.force_login(UserFactory())
        film = FilmFactory()
        assert client.get(_url(film.tmdb_id)).status_code == 404

    def test_an_unknown_film_is_a_404(self, client):
        client.force_login(UserFactory())
        assert client.get(_url(999999999)).status_code == 404


class TestLookUps:
    """A name the writer marked with [[double brackets]] becomes a link to a
    Wikipedia search for it."""

    def _guide(self, client, text, lead="A claim."):
        from catalog.models import WatchGuide

        client.force_login(UserFactory())
        film = _canon_film()
        point = {"lead": lead, "text": text}
        WatchGuide.objects.create(film=film, case=[], briefing=[point] * 5)
        html = client.get(_url(film.tmdb_id)).json()["html"]
        return html.split('data-wg-section="briefing"')[1].split("</details>")[0]

    def test_a_marked_name_links_to_a_wikipedia_search_in_a_new_tab(self, client):
        section = self._guide(
            client, "In 1860 [[Giuseppe Garibaldi]] led the Redshirts into Sicily."
        )
        assert (
            'In 1860 <a class="wgwiki" href="https://en.wikipedia.org/wiki/'
            'Special:Search?search=Giuseppe+Garibaldi" target="_blank" '
            'rel="noopener">Giuseppe Garibaldi</a> led the Redshirts into Sicily.'
        ) in section
        assert "[[" not in section and "]]" not in section

    def test_a_name_with_awkward_characters_is_encoded_and_escaped(self, client):
        section = self._guide(client, "See [[Rock & Roll <AT&T>]] and [[Amélie]].")
        assert "search=Rock+%26+Roll+%3CAT%26T%3E" in section
        assert ">Rock &amp; Roll &lt;AT&amp;T&gt;</a>" in section
        assert "search=Am%C3%A9lie" in section
        assert "<AT&T>" not in section

    def test_markup_around_a_marked_name_is_still_escaped(self, client):
        section = self._guide(client, "<script>x</script> [[Sicily]] <b>bold</b>")
        assert "<script>" not in section and "<b>bold</b>" not in section
        assert "&lt;script&gt;x&lt;/script&gt;" in section
        assert ">Sicily</a>" in section

    def test_a_marked_name_cannot_carry_a_link_of_its_own(self, client):
        section = self._guide(
            client, '[[" onmouseover="x]] and [[javascript:alert(1)]]'
        )
        assert 'onmouseover="x' not in section
        assert (
            section.count('href="https://en.wikipedia.org/wiki/Special:Search?search=')
            == 10
        )
        assert 'href="javascript' not in section

    def test_half_open_brackets_are_dropped_not_shown(self, client):
        section = self._guide(client, "A stray ]] here, then [[broken, and [[]] too.")
        assert "[[" not in section and "]]" not in section
        assert "A stray  here, then broken, and  too." in section
        assert "wgwiki" not in section.split("</style>")[-1]

    def test_a_claim_never_carries_a_link(self, client):
        section = self._guide(
            client, "Plain.", lead="Set during [[Italian unification]]."
        )
        assert (
            '<h3 class="wgpoint__lead">Set during Italian unification.</h3>' in section
        )
        assert "wgwiki" not in section.split("</h3>")[0]

    def test_text_with_no_marks_is_untouched(self, client):
        section = self._guide(client, "Nothing to look up here.")
        assert '<p class="wgpoint__text">Nothing to look up here.</p>' in section


class TestTheDebriefsSubtitle:
    def test_it_says_when_and_what(self, client):
        client.force_login(UserFactory())
        html = client.get(_url(_canon_film().tmdb_id)).json()["html"]
        section = html.split('data-wg-section="debrief"')[1].split("</details>")[0]
        assert (
            "Once you&#x27;ve finished the film, watch and read what others made of it."
            in section.replace("\u2019", "&#x27;").replace("&rsquo;", "&#x27;")
        )
        assert "What it all meant" not in section


class TestTheDescription:
    def test_the_films_overview_sits_under_its_title(self, client):
        client.force_login(UserFactory())
        film = _canon_film(
            title="Spirited Away",
            overview="A young girl becomes trapped in a strange world of spirits.",
        )
        html = client.get(_url(film.tmdb_id)).json()["html"]
        title_at = html.index('<h1 class="coll__title">Spirited Away</h1>')
        desc_at = html.index(
            '<p class="wguide__desc">A young girl becomes trapped in a strange '
            "world of spirits.</p>"
        )
        # Title, then the facts row, then the description, then the sections.
        assert (
            title_at
            < html.index('class="coll__meta"')
            < desc_at
            < html.index('data-wg-section="case"')
        )

    def test_it_is_escaped(self, client):
        client.force_login(UserFactory())
        film = _canon_film(overview="A <b>bold</b> claim & more.")
        html = client.get(_url(film.tmdb_id)).json()["html"]
        assert "A &lt;b&gt;bold&lt;/b&gt; claim &amp; more." in html

    def test_a_film_with_no_overview_shows_no_empty_paragraph(self, client):
        client.force_login(UserFactory())
        html = client.get(_url(_canon_film(overview="").tmdb_id)).json()["html"]
        assert "wguide__desc" not in html.split("</style>")[-1]


class TestTheMemberPageKnowsTheAddress:
    def test_the_page_fits_the_facts_row_to_one_line(self, client):
        member = UserFactory()
        client.force_login(member)
        html = client.get(f"/{member.profile_slug}/").content.decode()
        assert "function fitFacts()" in html
        assert "row.classList.add('is-tight')" in html

    def test_the_drill_in_reads_a_guide_hash_and_words_its_way_back(self, client):
        member = UserFactory()
        client.force_login(member)
        html = client.get(f"/{member.profile_slug}/").content.decode()

        assert r"/^#\/f\/(\d+)\/?$/" in html
        assert (
            "single film&rsquo;s &lt;b&gt;Watch Guide&lt;/b&gt; from the CineBrats canon"
            in html
        )


class TestTheFilmModalLinksToTheGuide:
    def test_a_member_gets_the_link_addressed_to_their_own_page(self, client):
        member = UserFactory()
        client.force_login(member)
        html = client.get(f"/{member.profile_slug}/").content.decode()

        assert 'id="fm-guide"' in html
        assert f'data-home="/{member.profile_slug}/"' in html
        assert "Watch Guide</a>" in html
        # .act sets display, so the hidden attribute needs its own rule.
        assert ".act[hidden]{display:none}" in html

    def test_a_logged_out_visitor_gets_one_for_the_public_page(self, client):
        # It used to be members-only; a film has a public page now
        # (tests/test_shared_links.py covers where it leads).
        member = UserFactory()
        html = client.get(f"/{member.profile_slug}/").content.decode()
        assert html.count('id="fm-guide"') == 1
        assert "data-home=" not in html


class TestTheMetricsRow:
    def test_it_states_the_films_year_director_collections_and_points(self, client):
        import datetime
        import re

        from scoring.scoring import fmt_points, get_canon_index

        client.force_login(UserFactory())
        film = _canon_film(
            title="The Matrix",
            director="Lana Wachowski, Lilly Wachowski",
            release_date=datetime.date(1999, 3, 31),
        )
        CollectionFilmFactory(film=film)  # a second collection

        html = client.get(_url(film.tmdb_id)).json()["html"]
        cells = dict(
            re.findall(
                # A value may sit inside one wrapping span (the collections
                # count is a tooltip trigger).
                r'cmeta__label">([^<]*)</span>\s*<span class="cmeta__value">'
                r"(?:<span[^>]*>)?([^<]*)<",
                html,
            )
        )

        assert {
            k: v for k, v in cells.items() if k not in ("Trailer", "AI Watch Companion")
        } == {
            "Release Year": "1999",
            "Director": "Wachowski",
            "Collections": "2",
            "Cinephilia Points": fmt_points(get_canon_index()["value"][film.pk]),
        }

    def test_the_collections_count_names_its_collections_on_hover(self, client):
        import re

        from tests.factories import CollectionFactory

        client.force_login(UserFactory())
        film = FilmFactory(title="Parasite")
        for name in ("The Award Winners", "Greatest 250 <Films>"):
            CollectionFilmFactory(film=film, collection=CollectionFactory(name=name))

        html = client.get(_url(film.tmdb_id)).json()["html"]
        cell = re.search(
            r'cmeta__label">Collections</span>\s*<span class="cmeta__value">(.*?)'
            r"</span>\s*</div>",
            html,
            re.S,
        ).group(1)

        # The itemized tooltip, on a trigger a keyboard and a tap can reach.
        assert 'class="tip-rich__wrap wgtip" tabindex="0"' in cell
        assert '<span class="tip-rich__head">Collections</span>' in cell
        # Every collection by name, in name order, escaped.
        assert re.findall(r"<li>(.*?)</li>", cell) == [
            "Greatest 250 &lt;Films&gt;",
            "The Award Winners",
        ]
        assert "title=" not in cell
        # The light underline is the guide's own and travels with the fragment.
        assert ".wguide .wgtip{" in html

    @pytest.mark.parametrize(
        ("director", "surname"),
        [
            ("Stanley Kubrick", "Kubrick"),
            ("Joel Coen, Ethan Coen", "Coen"),
            ("Lars von Trier", "von Trier"),
            ("Guillermo del Toro", "del Toro"),
            ("Michael Powell, Emeric Pressburger", "Powell & Pressburger"),
            ("", ""),
            (None, ""),
        ],
    )
    def test_the_director_is_given_by_surname(self, director, surname):
        from catalog.views import _director_surnames

        assert _director_surnames(director) == surname


class TestTheToolbar:
    def test_it_no_longer_carries_the_viewers_rating(self, client):
        from scoring import mutations

        member = UserFactory()
        film = _canon_film()
        mutations.log_film(member, film, rating="0.75")
        client.force_login(member)
        html = client.get(_url(film.tmdb_id)).json()["html"]
        assert "Your Rating" not in html
        assert "0.75" not in html.split("</style>")[-1]

    def test_the_director_is_the_cell_marked_to_give_way(self, client):
        """The row must stay on one line; the host page hides the marked cell
        when it would wrap."""
        import re

        client.force_login(UserFactory())
        html = client.get(
            _url(_canon_film(director="Luchino Visconti").tmdb_id)
        ).json()["html"]
        marked = re.findall(
            r'<div class="cmeta" data-wg-director>\s*<span class="cmeta__label">([^<]*)<',
            html,
        )
        assert marked == ["Director"]
        assert ".coll__meta.is-tight [data-wg-director]{display:none}" in html

    def test_the_trailer_link_is_a_youtube_search_for_this_film(self, client):
        import datetime

        client.force_login(UserFactory())
        film = _canon_film(
            title="Blood Simple",
            director="Joel Coen",
            release_date=datetime.date(1985, 1, 18),
        )
        html = client.get(_url(film.tmdb_id)).json()["html"]
        assert (
            "https://www.youtube.com/results?search_query="
            "Blood+Simple+Joel+Coen+1985+trailer" in html
        )


class TestTheCaseSection:
    def test_it_opens_with_its_title_chip_and_when_to_read_line(self, client):
        client.force_login(UserFactory())
        html = client.get(_url(_canon_film().tmdb_id)).json()["html"]
        section = html.split('data-wg-section="case"')[1].split("</details>")[0]

        assert "The Case</h2>" in section
        assert 'class="wgsec__ico"' in section
        assert '<span class="wgchip wgchip--safe">No Spoilers</span>' in section
        assert "Why this film earns your time. Read before you commit." in section
        # The spoiler status lives in the chip, not in the sentence.
        assert "No spoilers." not in section

    def test_a_films_stored_guide_fills_both_written_sections(self, client):
        from catalog.models import WatchGuide

        client.force_login(UserFactory())
        film, other = _canon_film(title="The Matrix"), _canon_film()
        WatchGuide.objects.create(
            film=film,
            case=[{"lead": f"Case {i}.", "text": f"Why {i}."} for i in range(5)],
            briefing=[{"lead": f"Brief {i}.", "text": f"Know {i}."} for i in range(5)],
        )

        html = client.get(_url(film.tmdb_id)).json()["html"]
        for key, lead in (("case", "Case 0."), ("briefing", "Brief 0.")):
            section = html.split(f'data-wg-section="{key}"')[1].split("</details>")[0]
            assert section.count('class="wgpoint"') == 5
            assert f'<h3 class="wgpoint__lead">{lead}</h3>' in section
            assert "hasn&rsquo;t been written yet" not in section
        # Another film's page shows none of it.
        assert 'class="wgpoint"' not in client.get(_url(other.tmdb_id)).json()["html"]

    def test_a_film_with_no_guide_says_so_in_both_written_sections(self, client):
        client.force_login(UserFactory())
        html = client.get(_url(_canon_film().tmdb_id)).json()["html"]
        for key in ("case", "briefing"):
            section = html.split(f'data-wg-section="{key}"')[1].split("</details>")[0]
            assert "hasn&rsquo;t been written yet" in section
        debrief = html.split('data-wg-section="debrief"')[1].split("</details>")[0]
        assert "hasn&rsquo;t been written yet" not in debrief

    def test_stored_text_is_escaped_on_the_page(self, client):
        from catalog.models import WatchGuide

        client.force_login(UserFactory())
        film = _canon_film()
        point = {
            "lead": "<script>x</script>",
            "text": "a <b>b</b> <img src=x onerror=y>",
        }
        WatchGuide.objects.create(film=film, case=[point] * 5, briefing=[point] * 5)

        html = client.get(_url(film.tmdb_id)).json()["html"]
        assert "<script>x</script>" not in html
        assert html.count("&lt;script&gt;") == 10
        # The supporting text is escaped too, in both sections.
        assert "a <b>b</b>" not in html
        assert "<img src=x" not in html
        assert html.count("a &lt;b&gt;b&lt;/b&gt;") == 10

    @pytest.mark.parametrize("junk", [1, True, "x", {"lead": "a"}, [1, "x", None]])
    def test_a_hand_edited_guide_that_is_not_a_list_of_points_reads_as_empty(
        self, client, junk
    ):
        from catalog.models import WatchGuide

        client.force_login(UserFactory())
        film = _canon_film()
        guide = WatchGuide.objects.create(film=film, case=junk, briefing=[])
        assert guide.points("case") == []
        assert client.get(_url(film.tmdb_id)).status_code == 200

    def test_the_guides_styles_travel_with_the_fragment(self, client):
        """REGRESSION: the styles lived in the host page, so a page left open
        while the guide changed dressed new markup in old styles and the
        points arrived as a bare numbered list."""
        client.force_login(UserFactory())
        html = client.get(_url(_canon_film().tmdb_id)).json()["html"]
        assert ".wgpoint{" in html
        assert ".wgpoints{list-style:none" in html


class TestTheBriefingSection:
    def test_it_follows_the_case_with_its_own_head(self, client):
        client.force_login(UserFactory())
        html = client.get(_url(_canon_film().tmdb_id)).json()["html"]

        assert html.index('data-wg-section="case"') < html.index(
            'data-wg-section="briefing"'
        )
        section = html.split('data-wg-section="briefing"')[1].split("</details>")[0]
        assert "The Briefing</h2>" in section
        assert 'class="wgsec__ico"' in section
        assert '<span class="wgchip wgchip--safe">No Spoilers</span>' in section
        assert (
            "The cultural, political, and cinematic context this film assumes you have."
            in section
        )
        assert "Read right before you watch." in section


class TestTheDebriefSection:
    def test_it_comes_last_and_warns_of_spoilers(self, client):
        client.force_login(UserFactory())
        html = client.get(_url(_canon_film().tmdb_id)).json()["html"]
        assert html.index('data-wg-section="briefing"') < html.index(
            'data-wg-section="debrief"'
        )
        section = html.split('data-wg-section="debrief"')[1].split("</details>")[0]
        assert "The Debrief</h2>" in section
        assert (
            '<span class="wgchip wgchip--spoilers">Contains Spoilers</span>' in section
        )
        assert "No Spoilers" not in section

    def test_it_links_out_to_five_sites_searching_for_this_film(self, client):
        import datetime
        import html as html_lib
        import re

        client.force_login(UserFactory())
        film = _canon_film(
            title="Boogie Nights",
            director="Paul Thomas Anderson",
            release_date=datetime.date(1997, 10, 10),
            rt_slug=None,
        )
        html = client.get(_url(film.tmdb_id)).json()["html"]
        section = html.split('data-wg-section="debrief"')[1].split("</details>")[0]
        urls = [
            html_lib.unescape(u)
            for u in re.findall(r'class="wglink" href="([^"]+)"', section)
        ]

        assert urls == [
            "https://www.youtube.com/results?search_query="
            "Boogie+Nights+Paul+Thomas+Anderson+1997+analysis",
            "https://www.rottentomatoes.com/search?search=Boogie+Nights+1997",
            "https://substack.com/search/Boogie%20Nights%201997?searching=all_posts",
            "https://www.reddit.com/search/?q=Boogie+Nights+1997+discussion",
            "https://www.criterion.com/search?q=Boogie+Nights",
        ]
        # Each opens in a new tab and carries its own mark.
        assert section.count('target="_blank"') == 5
        assert section.count('class="wglink__logo"') == 5

    def test_it_carries_no_points_of_its_own(self, client):
        client.force_login(UserFactory())
        _canon_film(title="The Matrix", tmdb_id=603)
        html = client.get(_url(603)).json()["html"]
        section = html.split('data-wg-section="debrief"')[1].split("</details>")[0]
        assert 'class="wgpoint"' not in section


class TestTheSectionsCollapse:
    def test_each_section_is_a_closed_disclosure_headed_by_its_band(self, client):
        import re

        client.force_login(UserFactory())
        html = client.get(_url(_canon_film().tmdb_id)).json()["html"]

        opens = re.findall(r"<details class=\"wgsec\"[^>]*>", html)
        assert len(opens) == 3
        # Closed until the reader opens one.
        assert not any(" open" in tag for tag in opens)
        assert html.count('<summary class="wgsec__head">') == 3
        assert html.count('class="wgsec__chev"') == 3
