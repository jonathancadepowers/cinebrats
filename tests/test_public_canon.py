"""The canon is the public front door: a logged-out visitor can browse it
(root `/` and `/canon/`), gets a welcome/sign-in nudge, and sees member-only
actions (logging a film) replaced by a sign-in prompt — while an authenticated
user still gets the real Log-it control and no nudge. The old marketing landing
is preserved (not deleted) at `/welcome/`.
"""

import pytest

from tests.factories import CollectionFactory


@pytest.mark.django_db
class TestLoggerFilterDefault:
    """The pairing Logger always pre-selects the '21st Century' list as the focused
    starter pool (every visit — the old first-visit-only cookie/revert is gone).
    Works for guests and members alike; falls back to All films if it's absent."""

    def test_always_defaults_to_21st_century(self, client):
        col = CollectionFactory(name="Greatest Films of the 21st Century")
        for _ in range(2):  # every visit, not just the first — no revert
            body = client.get("/").content.decode()
            assert f'data-lg-filter data-value="{col.id}"' in body  # dropdown pre-set
            # the matching option is marked selected, and All films is not
            assert f'aria-selected="true" data-dd-opt="{col.id}"' in body
            assert 'aria-selected="true" data-dd-opt=""' not in body
            assert f">{col.name}</span>" in body  # button label shows the list

    def test_default_is_all_films_when_collection_absent(self, client):
        # no such collection in the DB → graceful fallback to All films
        body = client.get("/").content.decode()
        assert 'data-lg-filter data-value=""' in body


@pytest.mark.django_db
class TestGuestOnboardingProgress:
    def test_anon_logger_shows_pairing_progress_bar(self, client):
        # the pairing Logger's 10-film onboarding is the progress bar (which becomes
        # the "get your recommendations" button at 10) — present in the anon markup
        body = client.get("/").content.decode()
        assert "data-l2-prog" in body
        assert "unlock your recommended Collections" in body


@pytest.mark.django_db
class TestGoalsCopyCapitalization:
    def test_canon_uses_capital_collection_in_goals_copy(self, member_client):
        body = member_client.get("/canon/").content.decode()
        assert "intention to complete a Collection" in body
        assert "intention to complete a collection" not in body  # no lowercase left


@pytest.mark.django_db
class TestPublicLoggerHomepage:
    def test_root_is_logger_and_anon_200(self, client):
        # "/" now renders the (public) pairing Logger front door for a logged-out
        # visitor: hero value prop + the rate-10 progress bar + pairing modal
        r = client.get("/")
        assert r.status_code == 200
        body = r.content.decode()
        assert "deep corners of essential cinema" in body  # the hero value prop
        assert "data-l2-modal" in body  # the pairing modal
        assert "window.CBGuest" in body  # guest mode active
        assert 'id="guest-canon"' in body  # live-score island for guest rating
        # the persistent site-wide guest toast is suppressed here — the hero's value
        # prop already carries the "what is this / rate to get started" message
        assert "data-guest-toast" not in body

    def test_logger_path_anon_200(self, client):
        assert client.get("/logger/").status_code == 200

    def test_authed_root_redirects_to_canon(self, member_client):
        # a logged-in visitor to "/" lands on /canon, not the guest Logger
        r = member_client.get("/")
        assert r.status_code == 302
        assert r.headers["Location"] == "/canon/"

    def test_authed_logger_path_still_serves_logger(self, member_client):
        # explicit /logger/ still works for members (only the root redirects)
        assert member_client.get("/logger/").status_code == 200

    def test_no_leaked_template_comments_in_nav(self, client):
        # regression: multi-line {# #} comments leak as literal text (Django can't
        # span newlines in {# #}); these must be {% comment %} blocks instead.
        body = client.get("/").content.decode()
        assert "Live guest score" not in body  # base.html top-bar comment
        assert "Guest mode:" not in body  # the include-block comments
        assert "data-toast" in body  # the log/unlog confirmation toast element

    def test_logger_replenish_endpoint_anon_ok(self, client):
        # the pool-replenish JSON endpoint is reachable + safe for guests
        r = client.get("/logger/films/?n=1", HTTP_X_REQUESTED_WITH="fetch")
        assert r.status_code == 200

    def test_anon_logger_has_pairing_flow(self, client):
        # the guest onboarding is the pairing flow: the rate-10 progress bar + the
        # pairing modal (which replaced the old mobile "set your goals" nudge)
        body = client.get("/").content.decode()
        assert "data-l2-prog" in body  # the rate-10 progress bar
        assert "data-l2-modal" in body  # the pairing modal
        assert "reached_10_films" in body  # the milestone funnel event

    def test_member_logger_has_no_pairing_flow(self, member_client):
        # members never get the guest pairing flow (it's inside the anon-only block)
        body = member_client.get("/").content.decode()
        assert "data-l2-prog" not in body
        assert "data-l2-modal" not in body


@pytest.mark.django_db
class TestPublicCanon:
    def test_root_and_canon_are_anon_200(self, client):
        assert client.get("/").status_code == 200
        assert client.get("/canon/").status_code == 200

    def test_anon_canon_has_welcome_and_signin_nudge(self, client):
        body = client.get("/canon/").content.decode()
        # the dismissible welcome/sign-in nudge + its funnel event
        assert "data-guest-toast" in body  # persistent site-wide guest toast
        assert "public_canon_view" in body
        # the site-wide sign-in modal is available and gated actions open it
        assert 'id="signin-modal"' in body
        assert "data-open-signin" in body
        # guests get the REAL rating control (they rate locally), goal buttons, and
        # the client-side scoring island that powers the live guest score
        assert 'data-umami-event="film-log-open"' in body  # real "Log it"
        assert "Sign in to rate" not in body
        assert 'id="guest-canon"' in body
        assert "window.CBGuest" in body  # guest state/score engine present
        # the My Goals box + its recs render for guests too (client-side off CBGuest)
        assert "data-goals-box" in body
        assert 'id="goal-recs"' in body

    def test_member_canon_has_real_log_and_no_nudge(self, member_client):
        body = member_client.get("/canon/").content.decode()
        assert 'data-umami-event="film-log-open"' in body  # real Log it
        assert "Sign in to rate" not in body
        assert "data-guest-toast" not in body  # members get no guest toast

    def test_welcome_is_public_marketing_for_anon(self, client):
        r = client.get("/welcome/")
        assert r.status_code == 200
        body = r.content.decode()
        assert 'data-signup="google"' in body  # the marketing sign-in buttons
        assert "pitch_opened" in body

    def test_welcome_redirects_authed_to_canon(self, member_client):
        r = member_client.get("/welcome/")
        assert r.status_code == 302
        assert r.headers["Location"] == "/canon/"


@pytest.mark.django_db
class TestSigninModalAndProfile:
    def test_anon_canon_has_signin_modal_and_guest_mode(self, client):
        body = client.get("/canon/").content.decode()
        assert 'id="signin-modal"' in body  # the site-wide sign-in modal
        assert "window.CBGuest" in body  # the guest state/score module
        assert "data-guest-score" in body  # the live guest-score band in the top bar

    def test_anon_profile_opens_signin_modal_immediately(self, member, client):
        body = client.get(f"/{member.profile_slug}/").content.decode()
        assert 'id="signin-modal"' in body
        assert "CBSignin.open()" in body  # opened right away on an anon profile view
        # account/Settings links are rewired to open the modal
        assert "data-open-signin" in body

    def test_member_gets_no_signin_modal(self, member_client, member):
        # an authenticated viewer never gets the guest sign-in modal
        assert 'id="signin-modal"' not in member_client.get("/canon/").content.decode()
        assert (
            'id="signin-modal"'
            not in member_client.get(f"/{member.profile_slug}/").content.decode()
        )
