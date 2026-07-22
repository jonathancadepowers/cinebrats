"""Film-log score feedback is wired centrally in base.html, so every page (and
any future one) inherits it: glow always, fireworks only when the score rose."""

import pytest
from django.urls import reverse


@pytest.mark.django_db
def test_central_log_feedback_wired_on_every_page(member_client):
    # Any page extending base.html carries the central listeners + roll/fireworks.
    body = member_client.get(reverse("account_settings")).content.decode()
    assert "addEventListener('cb:film-logged'" in body
    assert "addEventListener('cb:film-unlogged'" in body
    assert "CBScore" in body and "CBFireworks" in body


@pytest.mark.django_db
def test_canon_dispatches_standard_events_not_local_bump(member_client):
    body = member_client.get(reverse("canon")).content.decode()
    # /canon now routes log/unlog through the shared events (→ central feedback)…
    assert "cb:film-logged" in body and "cb:film-unlogged" in body
    # …and no longer uses its old glow-only local score bump.
    assert "bumpScore" not in body
