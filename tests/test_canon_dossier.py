"""The Dossier modal on /canon: a per-collection modal opened from both the
Dossier chip and the collection title. The title opens the modal (NOT a link to
the /c/ page — those carry social/community elements we don't expose here)."""

from datetime import date

import pytest
from django.urls import reverse

from tests.factories import CollectionFactory, CollectionFilmFactory, LensFactory


def _collection(lens, name="French New Wave"):
    col = CollectionFactory(lens=lens, name=name)
    CollectionFilmFactory(
        collection=col,
        film__director="Jean-Luc Godard",
        film__release_date=date(1960, 1, 1),
        film__poster_path="/p.jpg",
    )
    return col


@pytest.mark.django_db
class TestCanonDossier:
    def test_dossier_chip_renders(self, member_client):
        lens = LensFactory(slug="movements", name="Movements")
        col = _collection(lens)
        body = member_client.get(reverse("canon_browse")).content.decode()
        # the Dossier chip carries the collection's id as its modal trigger
        assert f'class="coll__stat coll__crit" data-criteria="{col.id}"' in body
        assert ">Dossier</button>" in body

    def test_title_opens_dossier_not_a_link(self, member_client):
        lens = LensFactory(slug="movements", name="Movements")
        col = _collection(lens)
        body = member_client.get(reverse("canon_browse")).content.decode()
        # the title is a modal trigger carrying data-criteria...
        assert f'class="coll__namelink" data-criteria="{col.id}"' in body
        # ...and is a <button>, not a link — there's no standalone page it
        # could point to (the public /canon/ drill-in covers that job now)
        assert f'href="/c/{col.slug}/"' not in body

    def test_modal_shell_and_store_render(self, member_client):
        lens = LensFactory(slug="movements", name="Movements")
        col = _collection(lens)
        body = member_client.get(reverse("canon_browse")).content.decode()
        assert 'id="criteria-modal"' in body  # the modal shell
        assert 'id="crit-store"' in body  # the hidden per-collection content
        assert f'id="crit-{col.id}"' in body  # this collection's dossier content
