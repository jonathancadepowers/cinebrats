"""The shared "Back to Top" control appears on /logger, the profile, and /settings
(the same desktop control /canon has)."""

import pytest
from django.urls import reverse


@pytest.mark.django_db
def test_logger_has_back_to_top(member_client):
    body = member_client.get("/logger/").content.decode()  # signed-in-only
    assert "data-back-to-top" in body


def test_profile_has_back_to_top(member, member_client):
    body = member_client.get(
        reverse("profile", args=[member.profile_slug])
    ).content.decode()
    assert "data-back-to-top" in body


def test_settings_has_back_to_top(member_client):
    body = member_client.get(reverse("account_settings")).content.decode()
    assert "data-back-to-top" in body


@pytest.mark.django_db
def test_guide_has_back_to_top(client):
    body = client.get(reverse("guide")).content.decode()  # public
    assert "data-back-to-top" in body
