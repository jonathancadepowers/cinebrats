"""A logged-out visitor can read the canon at `/canon/` with the site-wide
sign-in modal available. The page carries NO viewer data for anyone — the member
browse tool that used to live at `/canon/browse/` is retired, and a member's own
progress lives on their page's Canon tab instead. The old marketing landing is
preserved (not deleted) at `/welcome/`. The public front door itself (`/`) is
covered by TestPublicHomepage below.
"""

import pytest


@pytest.mark.django_db
class TestGoalsCopyCapitalization:
    def test_canon_uses_capital_collection_in_goals_copy(self, member, member_client):
        """A Collection is a named thing on this site, so the goals copy says
        "Collection", never "collection". (The sentence this used to guard —
        "intention to complete a Collection" — moved into the set-a-goal
        modal when the running commentary above the table was dropped.)"""
        body = member_client.get(f"/{member.profile_slug}/").content.decode()
        assert "A goal is a Collection you&rsquo;re committing to finish" in body
        assert "is a collection you" not in body  # no lowercase left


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
        assert client.get("/canon/").status_code == 200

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

    def test_anon_canon_is_read_only_with_signin(self, client):
        self._seed_collection()
        body = client.get("/canon/").content.decode()
        assert "public_canon_view" in body  # funnel event
        # the site-wide sign-in modal is available and gated actions open it
        assert 'id="signin-modal"' in body
        assert "data-open-signin" in body
        # the guest toast has been removed from the codebase entirely
        assert "data-guest-toast" not in body

    def test_the_canon_carries_no_viewer_data_for_anyone(self, member_client):
        """Not an anon/member split any more — /canon/browse/ is gone, so the
        member-only furniture exists on no version of this page."""
        self._seed_collection()
        body = member_client.get("/canon/").content.decode()
        assert 'class="goals" data-goals-box' not in body  # My Goals box
        assert 'class="coll__stat coll__stat--seen"' not in body  # seen chips
        assert 'class="lensmeter"' not in body  # per-lens meter
        assert '<div class="statbox">' not in body  # whole-canon statbox
        assert 'class="coll__goal' not in body  # Add to Goals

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

    def test_the_canon_page_explains_itself_and_carries_no_toast(self, client):
        # The toast and its pitch modal used to ride on /canon/ too. The canon
        # page now says what CineBrats is in its own opening and offers the
        # wizard directly, so a toast saying the same thing again is gone.
        body = client.get("/canon/").content.decode()
        assert 'class="learn-toast' not in body
        assert 'id="pitch"' not in body
        assert 'class="hub-title"' in body
        assert 'class="hub-score"' in body

    def test_the_toast_is_not_dismissable_and_opens_the_pitch_modal(self, client):
        body = client.get("/guide/").content.decode()
        assert "measure your film literacy" in body  # its copy
        assert "More info" in body  # the modal-opening link text
        assert "learn-toast__x" not in body  # NON-dismissable (no close button)
        assert "data-open-pitch" in body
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
        body = client.get("/canon/").content.decode()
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
