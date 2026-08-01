import hmac

from django.conf import settings
from django.http import HttpResponseForbidden
from django.shortcuts import redirect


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
        "home",
        # The Logger is the public taste-pairing front door (also at "/"); the Canon
        # is publicly browsable. Guests rate films locally (guest mode) on both, saved
        # on sign-in. logger_films is the pool-replenish JSON endpoint; logger_pair is
        # the public one-shot pairing endpoint (guests use it before signing in).
        "logger",
        "logger2",  # legacy path → 301 redirect to /logger/ (must reach anon)
        "logger_films",
        "logger_pair",
        "canon",
        "welcome",
        "profile",
        "profile_timeline",
        "profile_card",
        "profile_card_instagram",
        "guide",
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
