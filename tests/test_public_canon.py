"""The canon is the public front door: a logged-out visitor can browse it
(root `/` and `/canon/`), gets a welcome/sign-in nudge, and sees member-only
actions (logging a film) replaced by a sign-in prompt — while an authenticated
user still gets the real Log-it control and no nudge. The old marketing landing
is preserved (not deleted) at `/welcome/`.
"""

import pytest

from tests.factories import CollectionFactory


@pytest.mark.django_db
class TestLoggerFirstVisitFilter:
    """First Logger view pre-selects the '21st Century' list; later views (cookie
    set) default back to All films. Works for guests and members alike."""

    def test_first_visit_defaults_to_21st_century_then_reverts(self, client):
        col = CollectionFactory(name="Greatest Films of the 21st Century")
        r1 = client.get("/")
        body1 = r1.content.decode()
        assert f'data-lg-filter data-value="{col.id}"' in body1  # dropdown pre-set
        # the matching option is marked selected, and All films is not
        assert f'aria-selected="true" data-dd-opt="{col.id}"' in body1
        assert 'aria-selected="true" data-dd-opt=""' not in body1
        assert f">{col.name}</span>" in body1  # button label shows the list
        assert r1.cookies.get("lg_seen") is not None  # visit recorded

        # second visit (client now carries the cookie) → back to All films
        body2 = client.get("/").content.decode()
        assert 'data-lg-filter data-value=""' in body2

    def test_default_is_all_films_when_collection_absent(self, client):
        # no such collection in the DB → graceful fallback to All films
        body = client.get("/").content.decode()
        assert 'data-lg-filter data-value=""' in body


@pytest.mark.django_db
class TestGuestOnboardingCounter:
    def test_anon_logger_shows_rank_10_counter(self, client):
        # guests get the same "rank 10 films" onboarding counter members see
        # (desktop-only via CSS; the markup is present in the anon logger)
        body = client.get("/").content.decode()
        assert "data-onb" in body
        assert "Rank at least 10 films" in body


@pytest.mark.django_db
class TestGoalsCopyCapitalization:
    def test_canon_uses_capital_collection_in_goals_copy(self, member_client):
        body = member_client.get("/canon/").content.decode()
        assert "intention to complete a Collection" in body
        assert "intention to complete a collection" not in body  # no lowercase left


@pytest.mark.django_db
class TestPublicLoggerHomepage:
    def test_root_is_logger_and_anon_200(self, client):
        # "/" now renders the (public) Logger front door for a logged-out visitor
        r = client.get("/")
        assert r.status_code == 200
        body = r.content.decode()
        assert "Log &amp; Rate" in body or "Rate These Films" in body  # logger UI
        assert "window.CBGuest" in body  # guest mode active
        assert 'id="guest-canon"' in body  # live-score island for guest rating
        # the persistent site-wide guest toast (what the site is + sign up to save)
        assert "data-guest-toast" in body
        assert "save your progress and set goals" in body  # the sign-up-to-save line

    def test_logger_path_anon_200(self, client):
        assert client.get("/logger/").status_code == 200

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

    def test_anon_logger_has_canon_nudge_toast(self, client):
        # the mobile-only guest "set your goals" nudge (shown after 10 rated
        # films, client-side) is present in the anon logger markup, with Canon
        # bolded and "set your goals" linking to /canon/
        body = client.get("/").content.decode()
        assert "data-canon-nudge" in body
        assert "Next up:" in body
        assert "<b>Canon</b>" in body
        assert 'href="/canon/" data-canon-nudge-go' in body

    def test_member_logger_has_no_canon_nudge_toast(self, member_client):
        # members never get the guest nudge (it's inside the anon-only block)
        assert "data-canon-nudge" not in member_client.get("/").content.decode()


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
