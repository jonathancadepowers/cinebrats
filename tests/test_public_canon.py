"""A logged-out visitor can browse the canon (`/canon/` and the browse tool at
`/canon/browse/`) with the site-wide sign-in modal available, but it is
BROWSE-ONLY — member-only chrome (Log it, My Goals, seen/progress/completed UI,
the whole-canon statbox, seen-filters) is hidden, leaving only the Dossier. An
authenticated user gets the full UI. The old marketing landing is preserved (not
deleted) at `/welcome/`. The public front door itself (`/`) is covered by
TestPublicHomepage below.
"""

import pytest


@pytest.mark.django_db
class TestGoalsCopyCapitalization:
    def test_canon_uses_capital_collection_in_goals_copy(self, member_client):
        body = member_client.get("/canon/browse/").content.decode()
        assert "intention to complete a Collection" in body
        assert "intention to complete a collection" not in body  # no lowercase left


@pytest.mark.django_db
class TestPublicHomepage:
    """ "/" is the onboarding wizard's opening letter for a logged-out visitor —
    the old anonymous rate-10-films/AI-pairing Logger homepage is retired.
    /logger/ is now a signed-in-only batch-logging tool."""

    def test_root_is_onboarding_letter_for_anon(self, client):
        body = client.get("/").content.decode()
        assert (
            "Your answers below are used to construct your public CineBrats profile"
            in body
        )

    def test_authed_root_redirects_to_own_page(self, member_client):
        r = member_client.get("/")
        assert r.status_code == 302
        assert r.headers["Location"] == "/profile/"

    def test_logger_requires_login(self, client):
        r = client.get("/logger/")
        assert r.status_code == 302

    def test_authed_logger_path_serves_logger(self, member_client):
        r = member_client.get("/logger/")
        assert r.status_code == 200
        assert "data-l2-grid" in r.content.decode()

    def test_no_leaked_template_comments_in_nav(self, client):
        # regression: multi-line {# #} comments leak as literal text (Django can't
        # span newlines in {# #}); these must be {% comment %} blocks instead.
        body = client.get("/").content.decode()
        assert "Live guest score" not in body  # base.html top-bar comment
        assert "Guest mode:" not in body  # the include-block comments


@pytest.mark.django_db
class TestPublicCanon:
    def test_root_and_canon_are_anon_200(self, client):
        assert client.get("/").status_code == 200
        assert client.get("/canon/browse/").status_code == 200

    @staticmethod
    def _seed_collection():
        # Collections in a lens, each with a poster'd film, so the per-collection /
        # per-lens markup (Dossier, seen chips, goal button, lens meter) renders.
        # Five collections trips show_canon_filter (>=5) so the filter box renders.
        from tests.factories import CollectionFilmFactory

        for i in range(5):
            CollectionFilmFactory(
                collection__lens__slug="movements",
                collection__lens__name="Movements",
                collection__name=f"Movement {i}",
                film__poster_path="/p.jpg",
            )

    def test_anon_canon_is_browse_only_with_signin(self, client):
        self._seed_collection()
        body = client.get("/canon/browse/").content.decode()
        assert "public_canon_view" in body  # funnel event
        # the site-wide sign-in modal is available and gated actions open it
        assert 'id="signin-modal"' in body
        assert "data-open-signin" in body
        # the guest toast has been removed from the codebase entirely
        assert "data-guest-toast" not in body
        # Canon is BROWSE-ONLY for a logged-out visitor: no "Log it", no My Goals,
        # no seen/progress/completed UI, no whole-canon statbox, no seen-filters.
        assert 'data-umami-event="film-log-open"' not in body  # no "Log it" button
        assert 'class="goals" data-goals-box' not in body  # My Goals box hidden
        assert 'id="goal-recs"' not in body  # …and its recs island
        assert 'class="coll__stat coll__stat--seen"' not in body  # seen/not-seen chips
        assert 'class="lensmeter"' not in body  # per-lens progress meter
        assert '<div class="statbox">' not in body  # Entire CineBrats Canon box
        # completed filter checkboxes hidden (the strings appear in JS, so match markup)
        assert 'type="checkbox" data-cf-hidecompleted' not in body
        assert 'type="checkbox" data-cf-almostdone' not in body
        assert 'class="coll__goal' not in body  # Add to Goals hidden
        # …but the Dossier button IS still shown (browse affordance)
        assert "data-criteria" in body

    def test_member_canon_has_full_ui(self, member_client):
        self._seed_collection()
        body = member_client.get("/canon/browse/").content.decode()
        assert 'data-umami-event="film-log-open"' in body  # real Log it
        assert 'class="coll__stat coll__stat--seen"' in body  # seen chips present
        assert 'class="lensmeter"' in body  # progress meter present
        assert '<div class="statbox">' in body  # canon statbox present
        assert (
            'type="checkbox" data-cf-hidecompleted' in body
        )  # completed filters present
        assert 'class="coll__goal' in body  # Add to Goals present
        assert "data-guest-toast" not in body  # the deleted toast is gone

    def test_welcome_is_public_marketing_for_anon(self, client):
        r = client.get("/welcome/")
        assert r.status_code == 200
        body = r.content.decode()
        assert 'data-signup="google"' in body  # the marketing sign-in buttons
        assert "pitch_opened" in body  # the pitch modal (now an included partial)


@pytest.mark.django_db
class TestLearnMoreToast:
    """The persistent, non-dismissable learn-more CTA toast + its reusable pitch
    modal show on Canon & Guide for logged-out visitors WITHOUT the cb_member
    cookie; the modal's CTA routes to onboarding (the public homepage)."""

    def test_toast_and_modal_on_anon_canon(self, client):
        body = client.get("/canon/browse/").content.decode()
        assert 'class="learn-toast' in body  # the persistent toast markup
        assert "measure your film literacy" in body  # its copy
        assert "More info" in body  # the modal-opening link text
        assert "learn-toast__x" not in body  # NON-dismissable (no close button)
        # "Learn more" opens the reusable pitch modal, whose CTA routes to onboarding
        assert "data-open-pitch" in body
        assert 'id="pitch"' in body
        assert 'class="pitch__go-btn" href="/"' in body
        assert "Become a CineBrat Now!" in body  # the CTA copy
        assert 'class="pitch__go"' in body  # CTA box (replaced the sign-in buttons)

    def test_toast_and_modal_on_anon_guide(self, client):
        body = client.get("/guide/").content.decode()
        assert 'class="learn-toast' in body
        assert 'id="pitch"' in body
        assert 'class="pitch__go-btn" href="/"' in body

    def test_hidden_for_returning_member_cookie_on_guide(self, client):
        # cb_member holders can view /guide (not redirected) but see no toast.
        client.cookies["cb_member"] = "true"
        r = client.get("/guide/")
        assert r.status_code == 200
        assert 'class="learn-toast' not in r.content.decode()

    def test_hidden_for_signed_in_members(self, member_client):
        assert (
            'class="learn-toast'
            not in member_client.get("/canon/browse/").content.decode()
        )
        assert 'class="learn-toast' not in member_client.get("/guide/").content.decode()

    def test_welcome_redirects_authed_to_own_page(self, member_client):
        r = member_client.get("/welcome/")
        assert r.status_code == 302
        assert r.headers["Location"] == "/profile/"


@pytest.mark.django_db
class TestSigninModalAndProfile:
    def test_anon_canon_has_signin_modal_and_guest_mode(self, client):
        body = client.get("/canon/browse/").content.decode()
        assert 'id="signin-modal"' in body  # the site-wide sign-in modal
        assert "window.CBGuest" in body  # the guest state/score module
        assert "data-guest-score" in body  # the live guest-score band in the top bar

    def test_anon_profile_renders_without_forced_signin_modal(self, member, client):
        # A shared profile must render cleanly for a logged-out visitor — the modal
        # is NOT auto-opened (product decision reversed). It's still reachable, so
        # the modal markup + the Settings-link rewire remain present.
        body = client.get(f"/{member.profile_slug}/").content.decode()
        assert 'id="signin-modal"' in body  # modal still available on click
        assert "CBSignin.open()" not in body  # but NOT auto-opened on load
        # account/Settings links are still rewired to open the modal on click
        assert "data-open-signin" in body

    def test_member_gets_no_signin_modal(self, member_client, member):
        # an authenticated viewer never gets the guest sign-in modal
        assert (
            'id="signin-modal"'
            not in member_client.get("/canon/browse/").content.decode()
        )
        assert (
            'id="signin-modal"'
            not in member_client.get(f"/{member.profile_slug}/").content.decode()
        )
