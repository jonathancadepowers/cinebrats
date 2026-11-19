"""The canon's size is ONE number, everywhere it is printed.

The homepage once said "5,975 Films" while the canon held 1,109: it counted
the canon index's ``film_ids`` — every film the scorer knows about, logged
films in no collection included — instead of ``canon_film_ids``. The count
has one definition, ``scoring.scoring.catalog_stats()``, and these tests hold
every page that prints it to that definition, and keep the trap key from
being read anywhere else.
"""

import pathlib
import re

import pytest

from scoring.scoring import catalog_stats
from tests.factories import CollectionFilmFactory, FilmFactory

ROOT = pathlib.Path(__file__).resolve().parent.parent

# The only module allowed to read the index's ``film_ids``: the scorer itself,
# which needs every scorable film. Everything that COUNTS the canon reads
# ``canon_film_ids`` or, better, ``catalog_stats()``.
_FILM_IDS_READERS = {"scoring/scoring.py"}
_FILM_IDS_KEY = re.compile(r"""\[\s*["']film_ids["']\s*\]""")
_SKIP_DIRS = {".venv", "node_modules", "tests", "migrations", "staticfiles", ".git"}


@pytest.fixture
def canon():
    """Three films in the canon, plus films that must never be counted: two
    in no collection (logged, tracked) and one a campaign took out."""
    for _ in range(3):
        CollectionFilmFactory()
    FilmFactory()
    FilmFactory()
    orphan = CollectionFilmFactory().film
    orphan.orphaned_via_campaign = True
    orphan.save()
    return 3


@pytest.mark.django_db
class TestOneNumberEverywhere:
    def test_the_definition_counts_the_canon_only(self, canon):
        assert catalog_stats()["film_count"] == canon

    def test_the_homepage(self, client, canon):
        body = client.get("/").content.decode()
        assert f'<div class="obd-metric"><b>{canon}</b><span>Films</span></div>' in body

    def test_the_canon_page(self, client, canon):
        body = client.get("/canon/").content.decode()
        assert f"<dt>Films</dt><dd>{canon}</dd>" in body

    def test_the_sign_up_wizard(self, client, canon):
        body = client.get("/onboarding/").content.decode()
        assert f"out of <b>{canon}</b>" in body
        assert f"CineBrats Canon<br>{canon} Films" in body

    def test_the_collection_count_has_one_definition_too(self, client, canon):
        n = catalog_stats()["collection_count"]
        assert f'<div class="obd-metric"><b>{n}</b><span>Collections</span></div>' in (
            client.get("/").content.decode()
        )
        assert (
            f"<dt>Collections</dt><dd>{n}</dd>"
            in client.get("/canon/").content.decode()
        )


def test_nothing_but_the_scorer_reads_the_scored_film_set():
    offenders = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if (
            _SKIP_DIRS & set(rel.parts)
            or rel.name.startswith("test")
            or rel.name == "conftest.py"
        ):
            continue
        if str(rel) in _FILM_IDS_READERS:
            continue
        if _FILM_IDS_KEY.search(path.read_text(encoding="utf-8", errors="ignore")):
            offenders.append(str(rel))
    assert offenders == [], (
        f"{offenders} read the canon index's 'film_ids' — every film the scorer "
        "knows, not the canon. Count the canon with catalog_stats()."
    )
