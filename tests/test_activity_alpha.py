"""Activity log — the Alphabetical view.

The diary's default is chronological; this is the other way through the same
films, filed by title the way a library shelves them. The filing rules are all
edge cases, so they get the coverage rather than the plumbing (which is the
same lazy-loaded index the periods already use).
"""

import pytest

from accounts.views import (
    _alpha_bucket,
    _alpha_sort_key,
    _alpha_sort_title,
    _canon_maps,
    _home_log_alpha,
    _home_log_group_rows,
)
from tests.factories import FilmFactory, UserFilmFactory


class TestFiling:
    @pytest.mark.parametrize(
        "title,bucket",
        [
            ("The Piano Teacher", "P"),  # leading article ignored
            ("A Clockwork Orange", "C"),
            ("An Education", "E"),
            ("Theatre of Blood", "T"),  # "The" only as a whole word
            ("Andrei Rublev", "A"),  # ...and "An" likewise
            ("Amélie", "A"),  # accents fold
            ("Ådalen 31", "A"),
            ("¡Three Amigos!", "T"),  # leading punctuation skipped
            ("8½", "num"),  # a number
            ("12 Angry Men", "num"),
            ("The 400 Blows", "num"),  # article gone, number underneath
            ("父子情", "num"),  # anything outside A-Z
            ("", "num"),
        ],
    )
    def test_a_title_files_under_its_first_real_letter(self, title, bucket):
        assert _alpha_bucket(title) == bucket

    def test_only_english_articles_are_stripped(self):
        """Stripping every language's would shelve Die Hard under H."""
        assert _alpha_bucket("Die Hard") == "D"
        assert _alpha_bucket("La Dolce Vita") == "L"
        assert _alpha_bucket("Le Samouraï") == "L"

    def test_the_article_is_dropped_from_the_sort_too(self):
        assert _alpha_sort_title("The Talented Mr. Ripley") == "talented mr. ripley"

    def test_numbers_sort_numerically_not_as_text(self):
        """Otherwise the catch-all reads 10, 12, 1922, 8½."""
        titles = ["(500) Days of Summer", "8½", "12 Angry Men", "1922", "The 400 Blows"]
        assert sorted(titles, key=_alpha_sort_key) == [
            "8½",
            "12 Angry Men",
            "The 400 Blows",
            "(500) Days of Summer",
            "1922",
        ]


@pytest.mark.django_db
class TestAlphaIndex:
    def test_it_lists_only_letters_that_have_films(self, member):
        for t in ("Amadeus", "Blue Velvet", "Zodiac"):
            UserFilmFactory(user=member, film=FilmFactory(title=t))
        assert [g["label"] for g in _home_log_alpha(member)] == ["A", "B", "Z"]

    def test_the_catch_all_comes_last(self, member):
        for t in ("Zodiac", "8½"):
            UserFilmFactory(user=member, film=FilmFactory(title=t))
        assert [g["label"] for g in _home_log_alpha(member)] == ["Z", "#"]

    def test_counts_follow_the_article_rule(self, member):
        for t in ("The Thing", "Tampopo", "A Prophet"):
            UserFilmFactory(user=member, film=FilmFactory(title=t))
        counts = {g["label"]: g["count"] for g in _home_log_alpha(member)}
        assert counts == {"P": 1, "T": 2}

    def test_a_campaign_orphaned_film_is_left_out(self, member):
        """Excluded from the canon everywhere, the diary included."""
        UserFilmFactory(user=member, film=FilmFactory(title="Amadeus"))
        UserFilmFactory(
            user=member,
            film=FilmFactory(title="Andrei Rublev", orphaned_via_campaign=True),
        )
        assert [g["count"] for g in _home_log_alpha(member)] == [1]


@pytest.mark.django_db
class TestAlphaRows:
    def test_one_letter_returns_its_films_in_filing_order(self, member):
        for t in ("Tampopo", "The Thing", "Take Shelter"):
            UserFilmFactory(user=member, film=FilmFactory(title=t))
        rows = _home_log_group_rows(member, _canon_maps(), "al-T")
        assert [r["title"] for r in rows] == ["Take Shelter", "Tampopo", "The Thing"]

    def test_a_letter_holds_films_whether_or_not_they_are_dated(self, member):
        """A period can only contain dated films; a letter mixes them, which is
        why the row's own watch date decides whether a date is rendered."""
        import datetime

        UserFilmFactory(
            user=member,
            film=FilmFactory(title="Tampopo"),
            watch_date=datetime.date(2020, 5, 1),
        )
        UserFilmFactory(
            user=member, film=FilmFactory(title="Tokyo Story"), watch_date=None
        )
        rows = _home_log_group_rows(member, _canon_maps(), "al-T")
        assert [r["title"] for r in rows] == ["Tampopo", "Tokyo Story"]
        assert [bool(r["logged_dt"]) for r in rows] == [True, False]

    def test_an_unknown_letter_key_is_rejected(self, member):
        """The view turns None into a 400 rather than returning everything."""
        assert _home_log_group_rows(member, _canon_maps(), "al-ZZ") is None
        assert _home_log_group_rows(member, _canon_maps(), "al-") is None

    def test_the_endpoint_serves_a_letter(self, member, member_client):
        UserFilmFactory(user=member, film=FilmFactory(title="Amadeus"))
        resp = member_client.get(
            f"/{member.profile_slug}/activity-log-group/?group=al-A"
        )
        assert resp.status_code == 200
        assert [r["title"] for r in resp.json()["rows"]] == ["Amadeus"]

    def test_the_endpoint_rejects_a_bad_letter(self, member, member_client):
        resp = member_client.get(
            f"/{member.profile_slug}/activity-log-group/?group=al-%25"
        )
        assert resp.status_code == 400
