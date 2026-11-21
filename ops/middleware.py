import contextlib
import hmac
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.utils import timezone


class OriginVerifyMiddleware:
    """Reject requests that did not come through Cloudflare.

    Cloudflare injects a secret header (``X-Origin-Verify``) on every request it
    proxies to the origin (via a Transform Rule). Anyone hitting the Heroku
    origin URL directly — bypassing the edge WAF, Bot Fight, DDoS protection, and
    the ``/admin`` challenge — won't have it, so those requests get a 403.

    Enforced ONLY in production (``DEBUG`` off) AND only once the shared secret is
    configured (``ORIGIN_SHARED_SECRET``). Otherwise it's a complete no-op — so
    it's safe in dev/CI and safe to ship before the secret exists (the secret can
    be set afterward to switch enforcement on with no code change). Runs first
    (right after ``SecurityMiddleware``) so a direct hit is refused before any
    work — including static-file serving — happens.
    """

    HEADER = "HTTP_X_ORIGIN_VERIFY"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Read settings per-request (not at init) so tests can override_settings.
        secret = settings.ORIGIN_SHARED_SECRET
        if secret and not settings.DEBUG:
            presented = request.META.get(self.HEADER, "")
            if not hmac.compare_digest(presented, secret):
                return HttpResponseForbidden("Direct origin access is not allowed.")
        return self.get_response(request)


class LoginRequiredMiddleware:
    """Default-deny access: every page requires login EXCEPT the public ones —
    the marketing homepage (``/``) and any user's public profile page. Anonymous
    visitors to any other page are redirected to the homepage, which is the
    sign-in landing.

    Authenticated users pass straight through here; area-specific rules (e.g.
    staff-only ``/admin``) are enforced by the views themselves. Must run after
    ``AuthenticationMiddleware`` so ``request.user`` is populated.
    """

    # url_names anonymous users may reach (the homepage, public profiles, the
    # profile timeline's "load more" endpoint that a public profile page calls,
    # and the Guide — which carries the privacy policy / terms / legal notices
    # that must be publicly reachable, e.g. for Google/Apple sign-in compliance).
    PUBLIC_URL_NAMES = {
        # The onboarding wizard's opening letter is the public front door (also
        # at "/"); the Canon is publicly browsable, guest-mode goal-setting on
        # both, saved on sign-in. /logger/ itself is now a signed-in-only tool
        # (not listed here) — the old anonymous rate-10-films/AI-pairing flow
        # that used to live there is retired.
        "home",
        "logger2",  # legacy /logger2 path → 301 redirect to /logger/ (must reach anon)
        "canon",
        # Film-name half of the Search tool on /canon/ — collections are
        # searched client-side off the rendered card grid, but the public page
        # ships no film data up front, so a query has to hit this endpoint.
        "canon_search",
        # Film half of the Random tool on /canon/ — same rationale as
        # canon_search: no film data ships up front on the public page.
        "welcome",
        # The public sign-up wizard, plus its two anonymous-safe TMDB search
        # endpoints (Taste + Top Ten steps need a live search while logged out).
        "onboarding",
        "onboarding_movie_search",
        "onboarding_person_search",
        "onboarding_pair",
        "onboarding_pick_meta",
        "onboarding_letterboxd_stash",
        "onboarding_letterboxd_discard",
        # /letterboxd/: the Letterboxd landing page and its username check.
        "letterboxd_landing",
        "letterboxd_guest_connect",
        # The goals email's one-click unsubscribe works with no login.
        "email_unsubscribe",
        "email_resubscribe",
        "profile",
        # Activity log's lazy-loaded groups — a public profile page ships only
        # the first section's rows up front (see accounts.views._home_log),
        # so a logged-out visitor opening any other section needs this to
        # fetch it.
        "activity_log_group",
        # Same rationale, for the "Films Watched" resonance bands' "Show all"
        # expander (see accounts.views._home_watched_groups).
        "activity_watched_group",
        # The member page's Watch Guides explorer fills itself from this when
        # its box is opened, so a logged-out visitor needs it too.
        "profile_watch_guides",
        # Read-only per-film payload for the shared modal. A public member page
        # carries film ids only and hydrates on first click, so a logged-out
        # visitor needs this to open a film at all.
        "film_modal_data",
        "film_modal_data_by_tmdb",
        # Read-only collection region, used by both drill-ins (/canon/ and
        # the member page's Canon tab). There is no standalone page at this point — the
        # drill-in IS the collection page — so this fragment endpoint is one
        # of the few things left under /c/<slug>/.
        "collection_fragment",
        # Crawler plumbing — must answer without a session.
        "robots",
        "sitemap",
        "google_site_verification",  # Search Console's ownership file
        # A film's Watch Guide as a public page (/f/<tmdb_id>/). The fragment
        # the member drill-in fetches stays members-only.
        "watch_guide_page",
        "watch_guide_random",  # "Recommend a Movie" on /canon/: a random film page
        "collection_page",  # a collection as a public page (/c/<slug>/)
        # The registered-member count: one number, readable from outside.
        "member_count",
        # The site's own event counter: a page's script posts here, signed in or not.
        "analytics_event",
        "profile_card",
        "profile_card_instagram",
        "guide",
        "viz_dubois",  # DESIGN MOCKUPS (fake data) — public so they're easy to review
        "viz_dots",
        "viz_timeline",
    }
    # path prefixes anonymous users may reach (auth flows + assets).
    PUBLIC_PREFIXES = ("/accounts/", "/static/", "/media/", "/.well-known/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if request.user.is_authenticated:
            return None
        path = request.path
        if path == "/" or any(path.startswith(p) for p in self.PUBLIC_PREFIXES):
            return None
        match = request.resolver_match
        if match and match.url_name in self.PUBLIC_URL_NAMES:
            return None
        return redirect("/")


class ReturningMemberMiddleware:
    """Recognize a returning *member* who is currently logged out and send them to
    the marketing homepage (``/welcome/``) — a re-login nudge — instead of the
    guest Logger front door.

    How the browser is recognized: while a member is signed in (and hasn't opted
    out), we drop a first-party ``cb_member=true`` cookie on their device. It has no
    identifier and does no tracking — it's a boolean "this browser has an account"
    flag (a functional cookie). Two behaviors:

    * **Redirect** — an ANONYMOUS request that carries the cookie and is a real page
      navigation (an HTML ``GET``) is redirected to ``/welcome/``. Signed-in users
      are never redirected here (the cookie is "not used" while logged in — the
      Logger handles routing them on to ``/canon``). Auth/admin/asset paths, the
      **Guide** (public legal pages a logged-out member must still reach), and the
      welcome page itself are exempt so sign-in still works and there's no loop.
    * **Cookie upkeep** — on any authenticated response we ensure the cookie matches
      the member's preference: set it when they haven't opted out (so it's present
      from their first signed-in response onward — including right after signup),
      and delete it the moment they have opted out (``member_cookie_disabled``).

    Must run after ``AuthenticationMiddleware`` (needs ``request.user``) and before
    ``LoginRequiredMiddleware`` so the ``/welcome`` redirect wins over default-deny.
    """

    COOKIE = "cb_member"
    COOKIE_VALUE = "true"
    MAX_AGE = 400 * 24 * 3600  # ~400 days (the browser cap); refreshed each visit
    # Anonymous requests under these prefixes are never redirected — sign-in flows,
    # the admin login, static assets, and the Guide (public legal/privacy pages a
    # logged-out member must still be able to read) must stay reachable.
    EXEMPT_PREFIXES = (
        "/accounts/",
        "/admin/",
        "/static/",
        "/media/",
        "/.well-known/",
        "/guide",
        # A shared collection link must open for a logged-out member too, not
        # bounce them to /welcome.
        "/c/",
    )
    # Public profiles live at the root (``/<slug>/``), so they can't be exempted by
    # prefix — exempt them by URL name instead, so a shared profile link renders for
    # everyone (including a logged-out member who still has the cb_member cookie).
    EXEMPT_URL_NAMES = frozenset(
        {
            "profile",
            "profile_card",
            "profile_card_instagram",
            # The public canon page is the breadcrumb target from every
            # collection page and a search-engine landing spot, so it has to
            # render for a logged-out member rather than bouncing them. Named
            # rather than prefixed so any future /canon/* tool
            # keeps the old re-login nudge.
            "canon",
            # A count, not a page: opening it in a browser that carries the
            # cookie must show the number, not the welcome screen.
            "member_count",
            # An event a page reports must reach the counter, not the welcome screen.
            "analytics_event",
            # Search Console's ownership file is for Google, whoever asks.
            "google_site_verification",
            # A film page reached from a search has to open for a logged-out
            # member too, not bounce them to the welcome screen.
            "watch_guide_page",
            "watch_guide_random",
            # Where the Letterboxd outreach links land: it must open for a
            # logged-out member too, not bounce them to the welcome screen.
            "letterboxd_landing",
            "letterboxd_guest_connect",
            "email_unsubscribe",
            "email_resubscribe",
        }
    )

    def __init__(self, get_response):
        self.get_response = get_response
        self._welcome_path = None

    def welcome_path(self):
        if self._welcome_path is None:
            from django.urls import reverse

            self._welcome_path = reverse("welcome")
        return self._welcome_path

    def _should_redirect(self, request):
        if request.method != "GET" or request.user.is_authenticated:
            return False
        if request.COOKIES.get(self.COOKIE) != self.COOKIE_VALUE:
            return False
        # Only real page navigations (browsers send text/html) — never XHR/JSON,
        # image (card PNGs / OG unfurls), or other asset fetches.
        if "text/html" not in request.headers.get("Accept", ""):
            return False
        path = request.path
        if path == self.welcome_path() or path.rstrip(
            "/"
        ) == self.welcome_path().rstrip("/"):
            return False
        if any(path.startswith(p) for p in self.EXEMPT_PREFIXES):
            return False
        # Public profile routes (root-level, so not prefix-matchable) stay reachable.
        from django.urls import Resolver404, resolve

        try:
            if resolve(path).url_name in self.EXEMPT_URL_NAMES:
                return False
        except Resolver404:
            pass
        return True

    def __call__(self, request):
        if self._should_redirect(request):
            # Carry the page they were actually headed to along as ?next= —
            # /welcome reads it and, if they sign back in from there, sends
            # them on to it instead of the generic post-login default.
            qs = urlencode({"next": request.get_full_path()})
            return redirect(f"{self.welcome_path()}?{qs}")
        response = self.get_response(request)
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            disabled = getattr(user, "member_cookie_disabled", False)
            present = request.COOKIES.get(self.COOKIE) == self.COOKIE_VALUE
            if disabled:
                if self.COOKIE in request.COOKIES:
                    response.delete_cookie(self.COOKIE, path="/", samesite="Lax")
            elif not present:
                response.set_cookie(
                    self.COOKIE,
                    self.COOKIE_VALUE,
                    max_age=self.MAX_AGE,
                    secure=settings.SESSION_COOKIE_SECURE,
                    httponly=True,
                    samesite="Lax",
                    path="/",
                )
        return response


class LastSeenMiddleware:
    """Stamp ``User.last_seen_at`` on each authenticated request so /admin can show
    who's currently active. Throttled to at most one write per user per ``THROTTLE``
    seconds (a single cheap UPDATE, no save signals), and best-effort — a hiccup
    here must never affect the response. Must sit after AuthenticationMiddleware."""

    THROTTLE = 60  # seconds between writes for a given user

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        with contextlib.suppress(Exception):
            user = getattr(request, "user", None)
            if user is not None and user.is_authenticated:
                now = timezone.now()
                last = getattr(user, "last_seen_at", None)
                if last is None or (now - last).total_seconds() >= self.THROTTLE:
                    # NB: request.user is a SimpleLazyObject, so type(user) is NOT
                    # the User class — use the concrete model for the .update().
                    get_user_model().objects.filter(pk=user.pk).update(last_seen_at=now)
        return response


class DevNoCacheHTMLMiddleware:
    """In DEBUG only: tell browsers not to cache HTML pages, so template and
    inline-CSS edits show up on a normal reload (no hard-refresh needed). Never
    added in production (see settings — it's appended only when DEBUG)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if response.get("Content-Type", "").startswith("text/html"):
            response["Cache-Control"] = "no-store, must-revalidate"
        return response
