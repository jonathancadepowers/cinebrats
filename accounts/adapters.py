"""allauth adapters.

Third-party-only sign-in. New social users are ordinary members — never staff,
never superuser — regardless of what a provider sends. /admin access is granted
by hand to explicitly-elevated accounts only.
"""

from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter


class AccountAdapter(DefaultAccountAdapter):
    def get_login_redirect_url(self, request):
        """Honor an explicit ``next`` (e.g. the /logger taste-pairing sign-up, which
        sends the new member to /canon to see their recommended goals); otherwise
        fall back to the default (``LOGIN_REDIRECT_URL`` = /canon/). A fresh signup
        lands there at onboarding state 2, so the welcome toast greets them."""
        from allauth.account.utils import get_next_redirect_url

        nxt = get_next_redirect_url(request)
        if nxt:
            return nxt
        return super().get_login_redirect_url(request)

    def get_signup_redirect_url(self, request):
        # Fresh social signups use this hook, not get_login_redirect_url.
        return self.get_login_redirect_url(request)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def save_user(self, request, sociallogin, form=None):
        user = super().save_user(request, sociallogin, form=form)
        # New social users are ordinary members — never staff/superuser, whatever
        # the provider sends. /admin access is granted by hand.
        if user.is_staff or user.is_superuser:
            user.is_staff = False
            user.is_superuser = False
            user.save(update_fields=["is_staff", "is_superuser"])
        # Arm the signed_up conversion event (see catalog.context_processors +
        # base.html). save_user runs only when a NEW social account is created, so
        # this is a reliable hook independent of the user_signed_up signal's timing.
        try:
            if request is not None and hasattr(request, "session"):
                request.session["cb_signed_up"] = True
        except Exception:  # noqa: S110 - never let analytics wiring break signup
            pass
        return user
