"""The homepage's third feature box: the Film Guides, beside the Cinephilia
Score and the Shareable Badges, in the same panel style."""

import re

import pytest

from accounts.onboarding import DEMO_GUIDES, _demo_guides
from catalog.models import WatchGuide
from tests.factories import CollectionFilmFactory, FilmFactory


def _guide(title="Tokyo Story", year=1953, director="Yasujirō Ozu", leads=None):
    film = FilmFactory(title=title, director=director)
    film.release_date = film.release_date.replace(year=year)
    film.save()
    CollectionFilmFactory(film=film)
    leads = leads or ["It is patient.", "It is kind.", "It [[ends]] quietly."]
    case = [{"lead": lead, "text": "Because [[Ozu]] says so."} for lead in leads]
    case += [{"lead": "More.", "text": "And more."}] * (5 - len(case))
    WatchGuide.objects.create(film=film, case=case, briefing=case)
    return film


def _home(client):
    return client.get("/").content.decode()


def _panel(body):
    return re.search(
        r'<section class="obd-panel obd-panel--guides".*?</section>', body, re.S
    ).group(0)


@pytest.mark.django_db
class TestTheGuidesBox:
    def test_it_is_the_third_box_after_the_score_and_the_badges(self, client):
        _guide()
        body = _home(client)
        score = body.index("01 &middot; The Cinephilia Score")
        badges = body.index("02 &middot; Shareable Badges")
        guides = body.index("03 &middot; Film Guides")
        assert score < badges < guides

    def test_it_uses_the_same_panel_parts_as_the_other_two(self, client):
        _guide()
        panel = _panel(_home(client))
        for part in (
            "obd-panel__eyebrow",
            "obd-panel__t",
            "obd-panel__d",
            "obd-panel__list",
            "obd-lens__head",
        ):
            assert part in panel

    def test_the_three_boxes_sit_in_one_row_on_a_wide_screen(self, client):
        body = _home(client)
        trio = re.search(r"\.obd-duo\{[^}]*\}", body).group(0)
        assert "grid-template-columns:repeat(3,minmax(0,1fr))" in trio

    def test_on_a_wide_screen_the_panels_are_as_wide_as_the_shelf(self, client):
        body = _home(client)
        shelf = re.search(r"\.obd-shelf\{[^}]*\}", body).group(0)
        assert "margin-left:calc(-1 * clamp(1.2rem,4vw,3rem))" in shelf
        duo = re.search(r"\.obd-duo\{--obd-bleed[^}]*\}", body).group(0)
        assert "margin-left:calc(-1 * var(--obd-bleed))" in duo
        assert "margin-right:calc(-1 * var(--obd-bleed))" in duo
        # the shelf's bleed is 3rem once the screen is wide; so is the panels'
        assert "@media (min-width:1300px){.obd-duo{--obd-bleed:3rem}}" in body

    def test_it_says_what_a_guide_holds(self, client):
        _guide()
        panel = _panel(_home(client))
        assert "A Guide to Every Film in the Canon" in panel
        assert "Why the film is worth watching" in panel
        assert "Spoiler-free background" in panel
        assert "Links to reviews and essays" in panel

    def test_it_shows_a_real_guide_and_links_to_it(self, client):
        film = _guide()
        panel = _panel(_home(client))
        assert "Tokyo Story" in panel
        assert "1953" in panel and "Yasujirō Ozu" in panel
        assert f'href="/f/{film.tmdb_id}/"' in panel

    def test_the_card_shows_the_cases_claims_with_the_brackets_gone(self, client):
        _guide()
        panel = _panel(_home(client))
        assert "It is patient." in panel
        assert "It ends quietly." in panel
        assert "[[" not in panel

    def test_its_watch_guide_link_opens_the_canons_film_guides(self, client):
        panel = _panel(_home(client))
        assert (
            '<a href="/canon/#watch-guides" target="_blank" rel="noopener">Watch Guide</a>'
            in panel
        )

    def test_with_no_guides_written_the_box_still_explains_itself(self, client):
        panel = _panel(_home(client))
        assert "A Guide to Every Film in the Canon" in panel
        assert "obd-gcard" not in panel


@pytest.mark.django_db
class TestTheGuidesShown:
    def test_only_canon_films_are_shown(self):
        _guide(title="In the canon")
        film = FilmFactory(title="In no collection")
        point = [{"lead": "A.", "text": "B."}] * 5
        WatchGuide.objects.create(film=film, case=point, briefing=point)
        assert [g["title"] for g in _demo_guides()] == ["In the canon"]

    def test_a_film_taken_out_of_the_canon_is_not_shown(self):
        film = _guide(title="Orphaned")
        film.orphaned_via_campaign = True
        film.save()
        assert _demo_guides() == []

    def test_it_shows_at_most_a_handful(self):
        for i in range(DEMO_GUIDES + 3):
            _guide(title=f"Film {i}")
        assert len(_demo_guides()) == DEMO_GUIDES

    def test_each_carries_three_claims(self):
        _guide(leads=["One.", "Two.", "Three.", "Four."])
        assert _demo_guides()[0]["leads"] == ["One.", "Two.", "Three."]


@pytest.mark.django_db
class TestTheCallToAction:
    """The homepage's one call to action glows, gently, so the eye finds it."""

    def test_the_join_bar_breathes_a_glow(self, client):
        body = _home(client)
        cta = re.search(r"\s\.obd-letter__cta\{position:relative[^}]*\}", body).group(0)
        assert "animation:obd-cta-glow" in cta
        assert "@keyframes obd-cta-glow" in body
        assert "@keyframes obd-cta-sheen" in body

    def test_it_holds_still_for_reduced_motion(self, client):
        body = _home(client)
        assert re.search(
            r"@media \(prefers-reduced-motion:reduce\)\{\.obd-letter__cta,"
            r"\.obd-letter__cta::after,\.obd-letter__cta svg\{animation:none\}",
            body,
        )
