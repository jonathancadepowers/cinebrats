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
    if request is not None and hasattr(request, "session"):
        request.session["cb_signed_up"] = True
