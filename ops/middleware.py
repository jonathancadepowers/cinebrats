from django.shortcuts import redirect


class LoginRequiredMiddleware:
    """Default-deny access: every page requires login EXCEPT the public ones —
    the marketing homepage (``/``) and any user's public profile page. Anonymous
    visitors to any other page are redirected to the homepage, which is the
    sign-in landing.

    Authenticated users pass straight through here; area-specific rules (e.g.
    staff-only ``/admin``) are enforced by the views themselves. Must run after
    ``AuthenticationMiddleware`` so ``request.user`` is populated.
    """

    # url_names anonymous users may reach (the homepage, public profiles, and the
    # profile timeline's "load more" endpoint that a public profile page calls).
    PUBLIC_URL_NAMES = {"home", "profile", "profile_timeline"}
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
