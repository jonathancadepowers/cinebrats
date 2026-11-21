"""Unsubscribe and resubscribe for CineBrats' emails (the goals email, the
score-moved email), one switch for both: ``User.email_opt_out``.

No login: the link carries a signed token naming the member. Opening the link
only ASKS (a page with one Unsubscribe button), because mail scanners open
links on their own and must never unsubscribe anyone. The true one-click path
is the mail client's own (RFC 8058: the ``List-Unsubscribe-Post`` header),
which POSTs to the same address with no CSRF token, which is why that view is
exempt; a POST only ever switches the email off.
"""

from django.http import Http404
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from .mail_goals import user_for_token

PAGE = "email_unsubscribed.html"


def _member(token):
    user = user_for_token(token)
    if user is None:
        raise Http404
    return user


def _set(user, opt_out):
    if user.email_opt_out != opt_out:
        user.email_opt_out = opt_out
        user.save(update_fields=["email_opt_out"])


@csrf_exempt
@require_http_methods(["GET", "POST"])
def email_unsubscribe(request, token):
    user = _member(token)
    if request.method == "GET":
        return render(request, PAGE, {"token": token, "ask": True})
    _set(user, True)
    return render(request, PAGE, {"token": token, "on": False})


@require_POST
def email_resubscribe(request, token):
    user = _member(token)
    _set(user, False)
    return render(request, PAGE, {"token": token, "on": True})
