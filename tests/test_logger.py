"""The /logger page — the drag-to-rate onboarding surface."""

import pytest


@pytest.mark.django_db
class TestLoggerPage:
    def test_refresh_button_and_filter_render_even_during_onboarding(
        self, member, member_client
    ):
        # The filter used to be hidden at onboarding_state == 1; it must now always
        # render, alongside the "Get 5 New Films" refresh control.
        member.onboarding_state = 1
        member.save(update_fields=["onboarding_state"])
        r = member_client.get("/logger/")
        assert r.status_code == 200
        body = r.content.decode()
        assert "data-lg-refresh" in body  # refresh button present
        assert "Get 5 New Films" in body  # its tooltip text
        assert "data-lg-filter" in body  # filter dropdown present at state 1
