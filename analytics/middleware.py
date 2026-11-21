"""Gives every browser a ``cb_vid`` cookie and records each HTML page it is served.

Runs after AuthenticationMiddleware (a page view carries the signed-in member).
Best-effort: a failure here is logged and the page is served regardless."""

import logging

from django.conf import settings

from . import bots, recording

log = logging.getLogger(__name__)


class AnalyticsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        try:
            self._handle(request, response)
        except Exception:
            log.exception("analytics: page view not recorded for %s", request.path)
        return response

    def _handle(self, request, response):
        if request.method != "GET" or recording.tracking_off(request):
            return
        if not response.get("Content-Type", "").startswith("text/html"):
            return
        if recording.excluded_path(request.path):
            return
        if "text/html" not in request.headers.get("Accept", ""):
            # A page's own fetches (Accept */*) are not page views. A script
            # asking for a page is: counted, as a bot, with no cookie.
            if bots.scripted(request):
                recording.record_page_view(
                    request, response, recording.new_vid(), True, force_bot=True
                )
            return
        vid = recording.cookie_vid(request)
        is_new = vid is None
        if is_new:
            vid = recording.new_vid()
            response.set_cookie(
                recording.COOKIE,
                vid,
                max_age=recording.MAX_AGE,
                secure=settings.SESSION_COOKIE_SECURE,
                httponly=True,
                samesite="Lax",
                path="/",
            )
        recording.record_page_view(request, response, vid, is_new)
