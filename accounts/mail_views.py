"""The goals email's unsubscribe and resubscribe (accounts.mail_goals).

Unsubscribing is one click and needs no login: the link carries a signed
token naming the member. A mail client's own one-click unsubscribe (RFC 8058,
the ``List-Unsubscribe-Post`` header) POSTs to the same address with no CSRF
token, which is why that view is exempt; it only ever switches the email off.
"""

from django.http import Http404
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from .mail_goals import user_for_token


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
    _set(user, True)
    return render(request, "email_unsubscribed.html", {"token": token, "on": False})


@require_POST
def email_resubscribe(request, token):
    user = _member(token)
    _set(user, False)
    return render(request, "email_unsubscribed.html", {"token": token, "on": True})
