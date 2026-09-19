"""The per-tab explainer notes: dismissed for good, on the account rather than
the device, and brought back as a set from /settings."""

import pytest

from accounts.views import TAB_NOTE_KEYS


@pytest.mark.django_db
class TestTabNotes:
    def test_a_new_account_sees_every_note(self, member, member_client):
        body = member_client.get(f"/{member.profile_slug}/").content.decode()
        assert member.dismissed_tab_notes == []
        for key in TAB_NOTE_KEYS:
            assert f'data-tabnote="{key}"' in body, key

    def test_dismissing_one_hides_only_that_one_and_persists(
        self, member, member_client
    ):
        r = member_client.post("/tab-note/dismiss/", {"key": "activity"})
        assert r.status_code == 200
        member.refresh_from_db()
        assert member.dismissed_tab_notes == ["activity"]

        body = member_client.get(f"/{member.profile_slug}/").content.decode()
        assert 'data-tabnote="activity"' not in body
        assert 'data-tabnote="taste"' in body

    def test_dismissing_twice_does_not_duplicate(self, member, member_client):
        member_client.post("/tab-note/dismiss/", {"key": "canon"})
        member_client.post("/tab-note/dismiss/", {"key": "canon"})
        member.refresh_from_db()
        assert member.dismissed_tab_notes == ["canon"]

    def test_an_unknown_key_is_refused(self, member, member_client):
        """The key is client-supplied and lands in a stored list, so the server
        decides what is a tab, not the caller."""
        r = member_client.post("/tab-note/dismiss/", {"key": "../../etc"})
        assert r.status_code == 400
        member.refresh_from_db()
        assert member.dismissed_tab_notes == []

    def test_a_visitor_sees_no_notes(self, member, member_client, client):
        """They explain the page to the person whose page it is."""
        body = client.get(f"/{member.profile_slug}/").content.decode()
        assert "data-tabnote=" not in body

    def test_the_settings_toggle_brings_them_all_back(self, member, member_client):
        member.dismissed_tab_notes = ["activity", "taste"]
        member.save(update_fields=["dismissed_tab_notes"])

        member_client.post("/settings/", {"form": "tab_notes", "tab_notes": "on"})

        member.refresh_from_db()
        assert member.dismissed_tab_notes == []

    def test_the_settings_toggle_can_hide_them_all(self, member, member_client):
        member_client.post("/settings/", {"form": "tab_notes"})  # unchecked
        member.refresh_from_db()
        assert set(member.dismissed_tab_notes) == set(TAB_NOTE_KEYS)

        body = member_client.get(f"/{member.profile_slug}/").content.decode()
        assert "data-tabnote=" not in body
