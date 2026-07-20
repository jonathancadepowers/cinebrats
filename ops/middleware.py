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
