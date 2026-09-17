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

    def test_owner_public_sees_instagram_share(self, client):
        u = _with_a_logged_film(
            UserFactory(profile_slug="igsharer", profile_private=False)
        )
        client.force_login(u)
        body = client.get(f"/{u.profile_slug}/").content.decode()
        assert "Share to Instagram" in body
        assert "data-share-instagram" in body
        # the Instagram card URL + caption are wired onto the control
        assert "/igsharer/card-instagram.png" in body
        assert "data-ig-caption=" in body

    def test_owner_public_sees_x_share(self, client):
        u = _with_a_logged_film(
            UserFactory(profile_slug="xsharer", profile_private=False)
        )
        client.force_login(u)
        body = client.get(f"/{u.profile_slug}/").content.decode()
        assert "Share to X" in body
        assert "data-share-x" in body
        # the figures the JS assembles into the tweet are wired onto the control
        assert "data-x-films=" in body
        assert "data-x-max=" in body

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
        u = UserFactory(profile_private=False, first_name="Sam")
        client.force_login(u)
        client.post(
            reverse("account_settings"),
            {"form": "profile", "profile_private": "on", "first_name": "Sam"},
        )
        u.refresh_from_db()
        assert u.profile_private is True

    def test_toggle_absent_sets_public(self, client):
        u = UserFactory(profile_private=True, first_name="Sam")
        client.force_login(u)
        client.post(
            reverse("account_settings"),
            {"form": "profile", "first_name": "Sam"},
        )
        u.refresh_from_db()
        assert u.profile_private is False
