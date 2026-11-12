"""Shareable profile: privacy (public by default), the OG:image score card, and
the /settings privacy toggle."""

import pytest
from django.urls import reverse

from tests.factories import (
    CollectionFilmFactory,
    FilmFactory,
    UserFactory,
    UserFilmFactory,
)


def _with_a_logged_film(user):
    """The share control only renders once there is something worth sharing, so
    every share test needs the owner to have logged at least one film."""
    film = FilmFactory()
    CollectionFilmFactory(film=film)
    UserFilmFactory(user=user, film=film)
    return user


@pytest.mark.django_db
class TestProfilePrivacy:
    def test_public_profile_visible_to_anon(self, client):
        u = UserFactory(profile_slug="pubby", profile_private=False)
        assert client.get(f"/{u.profile_slug}/").status_code == 200

    def test_private_profile_404_to_anon(self, client):
        u = UserFactory(profile_slug="hidden", profile_private=True)
        assert client.get(f"/{u.profile_slug}/").status_code == 404

    def test_private_profile_visible_to_owner(self, client):
        u = UserFactory(profile_slug="hidden2", profile_private=True)
        client.force_login(u)
        assert client.get(f"/{u.profile_slug}/").status_code == 200


@pytest.mark.django_db
class TestProfileCard:
    def test_card_png_for_public(self, client):
        u = UserFactory(profile_slug="cardguy", profile_private=False)
        r = client.get(f"/{u.profile_slug}/card.png")
        assert r.status_code == 200
        assert r["Content-Type"] == "image/png"
        assert r.content[:8] == b"\x89PNG\r\n\x1a\n"  # valid PNG

    def test_card_404_for_private_to_anon(self, client):
        u = UserFactory(profile_slug="cardhidden", profile_private=True)
        assert client.get(f"/{u.profile_slug}/card.png").status_code == 404

    def test_card_200_for_private_owner(self, client):
        u = UserFactory(profile_slug="cardowner", profile_private=True)
        client.force_login(u)
        assert client.get(f"/{u.profile_slug}/card.png").status_code == 200


@pytest.mark.django_db
class TestInstagramCard:
    def test_ig_card_png_for_public(self, client):
        u = UserFactory(profile_slug="igguy", profile_private=False)
        r = client.get(f"/{u.profile_slug}/card-instagram.png")
        assert r.status_code == 200
        assert r["Content-Type"] == "image/png"
        assert r.content[:8] == b"\x89PNG\r\n\x1a\n"  # valid PNG

    def test_ig_card_is_portrait_1080x1350(self, client):
        import io

        from PIL import Image

        u = UserFactory(profile_slug="igsize", profile_private=False)
        r = client.get(f"/{u.profile_slug}/card-instagram.png")
        assert Image.open(io.BytesIO(r.content)).size == (1080, 1350)

    def test_ig_card_404_for_private_to_anon(self, client):
        u = UserFactory(profile_slug="ighidden", profile_private=True)
        assert client.get(f"/{u.profile_slug}/card-instagram.png").status_code == 404

    def test_ig_card_200_for_private_owner(self, client):
        u = UserFactory(profile_slug="igowner", profile_private=True)
        client.force_login(u)
        assert client.get(f"/{u.profile_slug}/card-instagram.png").status_code == 200


@pytest.mark.django_db
class TestProfileOG:
    def test_public_profile_has_og_unfurl(self, client):
        u = UserFactory(profile_slug="oggy", profile_private=False)
        body = client.get(f"/{u.profile_slug}/").content.decode()
        assert 'property="og:image"' in body
        assert "/oggy/card.png" in body
        assert 'name="twitter:card"' in body

    def test_private_profile_has_no_og(self, client):
        u = UserFactory(profile_slug="noog", profile_private=True)
        client.force_login(u)
        body = client.get(f"/{u.profile_slug}/").content.decode()
        assert 'property="og:image"' not in body


@pytest.mark.django_db
class TestShareControl:
    # Assert on the button's visible label — it appears only in the gated markup,
    # not in the always-rendered share <script> (which references the selectors).
    LABEL = "Share this profile"  # wording is person-neutral now (the page is public)

    def test_owner_public_sees_share(self, client):
        u = _with_a_logged_film(
            UserFactory(profile_slug="sharer", profile_private=False)
        )
        client.force_login(u)
        body = client.get(f"/{u.profile_slug}/").content.decode()
        assert self.LABEL in body
        # the download link serves the Instagram card
        assert 'download="cinebrats-sharer-instagram.png"' in body
        assert "/sharer/card-instagram.png" in body

    def test_the_menu_offers_exactly_two_things(self, client):
        """Copy the public URL, or download the card. The X / Instagram /
        native-share items were removed."""
        u = _with_a_logged_film(
            UserFactory(profile_slug="twosharer", profile_private=False)
        )
        client.force_login(u)
        body = client.get(f"/{u.profile_slug}/").content.decode()
        assert "Copy public URL" in body and "data-share-copy" in body
        assert "Download score card" in body
        assert 'data-share-url="http://testserver/twosharer/"' in body
        for gone in (
            "Share to X",
            "data-share-x",
            "Share to Instagram",
            "data-share-instagram",
            "data-share-native",
            "Copy Share Text/Link",
        ):
            assert gone not in body

    def test_non_owner_has_no_share(self, client):
        owner = UserFactory(profile_slug="owner1", profile_private=False)
        client.force_login(UserFactory())
        body = client.get(f"/{owner.profile_slug}/").content.decode()
        assert self.LABEL not in body

    def test_owner_private_has_no_share(self, client):
        u = UserFactory(profile_slug="privo", profile_private=True)
        client.force_login(u)
        body = client.get(f"/{u.profile_slug}/").content.decode()
        assert self.LABEL not in body


@pytest.mark.django_db
class TestPrivacyToggle:
    def test_toggle_sets_private(self, client):
        u = UserFactory(profile_private=False)
        client.force_login(u)
        client.post(
            reverse("account_settings"),
            {"form": "profile", "profile_private": "on"},
        )
        u.refresh_from_db()
        assert u.profile_private is True

    def test_toggle_absent_sets_public(self, client):
        u = UserFactory(profile_private=True)
        client.force_login(u)
        client.post(
            reverse("account_settings"),
            {"form": "profile"},
        )
        u.refresh_from_db()
        assert u.profile_private is False


@pytest.mark.django_db
class TestTheCardCountsCanonFilms:
    """The portrait card says "I've seen X of the Y greatest films". Y is the
    canon, so X must be the canon films seen — a member's whole log includes
    films in no collection, and counting those printed "1898 of the 1120"."""

    def _log(self, user, *, canon, other):
        from tests.factories import CollectionFilmFactory, FilmFactory, UserFilmFactory

        for _ in range(canon):
            UserFilmFactory(user=user, film=CollectionFilmFactory().film)
        for _ in range(other):
            UserFilmFactory(user=user, film=FilmFactory())

    def test_seen_never_exceeds_the_canon(self):
        from accounts.views import _instagram_card_data
        from tests.factories import CollectionFilmFactory

        u = UserFactory(profile_slug="canoncount")
        self._log(u, canon=2, other=5)
        CollectionFilmFactory()  # a canon film they have not seen
        data = _instagram_card_data(u)
        assert data["films"] == "2"
        assert data["canon_total"] == "3"

    def test_counts_carry_thousands_separators(self):
        from accounts.card import _count

        assert _count(1898) == "1,898"
        assert _count(7) == "7"

    def test_decade_coverage_is_of_the_canon(self):
        from accounts.views import _card_data
        from tests.factories import FilmFactory

        u = UserFactory(profile_slug="deccount")
        self._log(u, canon=1, other=4)
        FilmFactory()  # held, in no collection, unseen: not part of the canon
        pcts = [d["pct"] for d in _card_data(u)["decades"] if d["pct"] is not None]
        assert pcts
        assert all(p <= 100 for p in pcts)
        assert max(pcts) == 100


@pytest.mark.django_db
class TestCardLinksCarryTheScoreVersion:
    """The card PNGs are cached at the edge for a day. The links to them carry
    the score version, so a card that changed is fetched fresh, not served stale."""

    def test_the_links_change_when_the_score_does(self, client):
        from scoring.models import UserScore

        u = UserFactory(profile_slug="verlink", profile_private=False)
        client.force_login(u)
        UserFilmFactory(user=u)
        UserScore.objects.update_or_create(user=u, defaults={"total_score": 1})
        first = client.get(f"/{u.profile_slug}/").content.decode()
        assert "/verlink/card-instagram.png?v=" in first
        assert "/verlink/card.png?v=" in first
        v1 = first.split("/verlink/card-instagram.png?v=")[1].split('"')[0]
        UserScore.objects.filter(user=u).update(
            updated_at=UserScore.objects.get(user=u).updated_at.replace(year=2030)
        )
        second = client.get(f"/{u.profile_slug}/").content.decode()
        v2 = second.split("/verlink/card-instagram.png?v=")[1].split('"')[0]
        assert v1 != v2


@pytest.mark.django_db
class TestTheCanonTabCountsEachFilmOnce:
    """The Canon tab's headline summed every collection's size, so a film in
    two collections was counted twice and the tab read "203 of 1,516" under a
    header reading "135 of 1,120"."""

    def test_a_film_in_two_collections_is_one_film(self):
        from accounts.views import _home_canon
        from catalog.models import Lens
        from tests.factories import CollectionFactory, CollectionFilmFactory

        u = UserFactory(profile_slug="oncecount")
        lists = Lens.objects.get(slug="lists")
        shared = CollectionFilmFactory(collection=CollectionFactory(lens=lists))
        CollectionFilmFactory(
            film=shared.film, collection=CollectionFactory(lens=lists)
        )
        CollectionFilmFactory(collection=shared.collection)  # unseen
        UserFilmFactory(user=u, film=shared.film)
        c = _home_canon({shared.film_id})
        assert (c["films_seen"], c["films_total"]) == (1, 2)
        assert c["pct"] == 50
        lens = next(x for x in c["lenses"] if x["rows"])
        assert (lens["films_seen"], lens["films_total"]) == (1, 2)

    def test_the_total_is_the_headers_total(self):
        """A film flagged as orphaned by a campaign is out of the canon even
        if a membership row survives; the tab read 1,121 beside the header's
        1,120."""
        from accounts.views import _home_canon
        from scoring.scoring import get_canon_index
        from tests.factories import CollectionFilmFactory, FilmFactory

        kept = CollectionFilmFactory()
        CollectionFilmFactory(
            collection=kept.collection, film=FilmFactory(orphaned_via_campaign=True)
        )
        c = _home_canon(set())
        assert c["films_total"] == len(get_canon_index()["canon_film_ids"]) == 1
