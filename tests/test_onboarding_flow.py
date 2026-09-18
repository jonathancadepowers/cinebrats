"""The onboarding state machine (accounts.User.onboarding_state):

    0  anon visitor, <10 films   (cookie-only, never in the DB)
    1  anon, 10+ films rated      (cookie-only)
    2  signed in — shows the one-time "Welcome to CineBrats!" toast
    3  dismissed the toast (terminal)

Every fresh account starts at state 2 (DB default) so the welcome toast greets it
once; the X posts to /onboarding/dismiss/ → state 3. Guests (states 0/1) are
tracked client-side in a cookie by the guest-mode script.
"""

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction


@pytest.mark.django_db
class TestFreshAccountDefault:
    def test_new_user_starts_at_state_2(self):
        # DB default: a freshly created account is at state 2 (welcome toast pending)
        u = get_user_model().objects.create_user(email="fresh@x.test", password="x")
        assert u.onboarding_state == 2

    @pytest.mark.parametrize("bad", [0, 1, 4])
    def test_db_constraint_rejects_anon_only_and_out_of_range_states(self, bad):
        # states 0/1 are anonymous (cookie-only); a persisted account must be 2 or 3.
        u = get_user_model().objects.create_user(email=f"b{bad}@x.test", password="x")
        u.onboarding_state = bad
        with pytest.raises(IntegrityError), transaction.atomic():
            u.save(update_fields=["onboarding_state"])


@pytest.mark.django_db
class TestWelcomeToast:
    def test_state_2_member_sees_welcome_toast(self, client):
        u = get_user_model().objects.create_user(email="w@x.test", password="x")
        assert u.onboarding_state == 2  # fresh
        client.force_login(u)
        body = client.get("/canon/").content.decode()
        assert "data-onb-toast" in body  # the toast renders
        assert "Welcome to CineBrats!" in body
        # Match the toast's OWN hrefs. Goals moved to the member page's Canon
        # tab when /canon/browse/ was retired, and the profile task now opens
        # the profile card on /settings rather than the public page.
        assert 'href="/profile/#canon"' in body
        assert 'href="/settings/#profile"' in body
        assert 'href="/logger/"' in body

    def test_state_3_member_sees_no_toast(self, client):
        u = get_user_model().objects.create_user(email="d@x.test", password="x")
        u.onboarding_state = 3
        u.save(update_fields=["onboarding_state"])
        client.force_login(u)
        body = client.get("/canon/").content.decode()
        assert "data-onb-toast" not in body  # dismissed → never again

    def test_anon_visitor_sees_no_welcome_toast(self, client):
        # states 0/1 are anonymous (cookie) — the member welcome toast is authed-only
        body = client.get("/canon/").content.decode()
        assert "data-onb-toast" not in body


@pytest.mark.django_db
class TestDismiss:
    def test_dismiss_sets_state_3(self, client):
        u = get_user_model().objects.create_user(email="x2@x.test", password="x")
        client.force_login(u)
        r = client.post("/onboarding/dismiss/", HTTP_X_REQUESTED_WITH="fetch")
        assert r.status_code == 200
        assert r.json()["ok"] is True
        u.refresh_from_db()
        assert u.onboarding_state == 3


@pytest.mark.django_db
class TestGuestCookieMarkup:
    def test_guest_mode_script_manages_the_onb_cookie(self, client):
        # the anon guest-mode script writes the cb_onb cookie (0/1) client-side
        body = client.get("/canon/").content.decode()
        assert "cb_onb=" in body  # the cookie writer is present for guests
