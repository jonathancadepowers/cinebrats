"""Signal wiring for accounts.

On a brand-new account (allauth's ``user_signed_up`` — fires once, at creation,
not on later logins) we stash a one-shot flag in the session. The analytics
context processor pops it on the next rendered page (the /canon landing), which
fires the ``signed_up`` Umami event exactly once — the true conversion signal
(account created), distinct from the ``signup_click`` intent event.
"""

from allauth.account.signals import user_signed_up
from django.dispatch import receiver


@receiver(user_signed_up)
def flag_new_signup(request, user, **kwargs):
    if request is None or not hasattr(request, "session"):
        return
    request.session["cb_signed_up"] = True
    # A SECOND flag with a different reader: catalog.views.guest_import pops this
    # to tell a fresh sign-up from someone signing back IN to an account they
    # already had. It can't share cb_signed_up above, which the analytics context
    # processor pops on the very next page render — before the flush POSTs.
    # Exact, unlike inferring it from how recently date_joined was stamped.
    request.session["cb_new_account"] = True
