"""``POST /a/e/``: a product event reported by the page's script.

Body ``{"n": name, "p": props, "u": path}`` (sent with ``navigator.sendBeacon``,
so as text/plain). Always answers 204 unless the event itself is malformed: a
request with no ``cb_vid`` cookie, from another site, from an opted-out device
or over the rate limit is dropped without a word, since the page that sent it
cannot do anything useful with an error."""

import json
import re

from django.core.cache import cache
from django.http import HttpResponse, HttpResponseBadRequest
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import bots, recording
from .models import Event, Visitor

NAME_RE = re.compile(r"^[a-z0-9_-]{1,60}$")
MAX_BODY = 4096
MAX_PROPS = 2048
PER_VISITOR_PER_MINUTE = 60


def _no_content():
    return HttpResponse(status=204)


def _clean_props(props):
    """A flat object of strings, numbers and booleans, at most 2 KB as JSON;
    None when it is anything else."""
    if props in (None, ""):
        return {}
    if not isinstance(props, dict):
        return None
    for k, v in props.items():
        if not isinstance(k, str) or not isinstance(v, (str, int, float, bool)):
            return None
    if len(json.dumps(props, separators=(",", ":"))) > MAX_PROPS:
        return None
    return props


def _same_site(request):
    origin = request.headers.get("Origin", "")
    if not origin:
        return True
    from urllib.parse import urlparse

    return (urlparse(origin).hostname or "") == request.get_host().split(":")[0]


def _over_limit(vid):
    key = f"an:ev:{vid}:{timezone.now():%Y%m%d%H%M}"
    try:
        n = cache.get(key, 0) + 1
        cache.set(key, n, 120)
    except Exception:
        return False
    return n > PER_VISITOR_PER_MINUTE


def _parse(body):
    """``(name, props, path)`` from a request body, or None when it is malformed."""
    if len(body) > MAX_BODY:
        return None
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    name = data.get("n")
    if not isinstance(name, str) or not NAME_RE.match(name):
        return None
    props = _clean_props(data.get("p"))
    if props is None:
        return None
    path = data.get("u") if isinstance(data.get("u"), str) else ""
    path = recording.safe_path(path.split("?")[0]) if path.startswith("/") else ""
    return name, props, path


@csrf_exempt
@require_POST
def analytics_event(request):
    if recording.tracking_off(request) or not _same_site(request):
        return _no_content()
    vid = recording.cookie_vid(request)
    if vid is None:
        return _no_content()
    parsed = _parse(request.body)
    if parsed is None:
        return HttpResponseBadRequest()
    name, props, path = parsed
    visitor = Visitor.objects.filter(vid=vid).first()
    if visitor is None or _over_limit(vid):
        return _no_content()
    user = getattr(request, "user", None)
    Event.objects.create(
        visitor=visitor,
        at=timezone.now(),
        name=name,
        props=props,
        path=path,
        user=user if user is not None and user.is_authenticated else None,
        is_bot=visitor.is_bot or bots.looks_like_a_bot(request),
    )
    return _no_content()
