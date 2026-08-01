"""allauth adapters.

Third-party-only sign-in. New social users are ordinary members — never staff,
never superuser — regardless of what a provider sends. /admin access is granted
by hand to explicitly-elevated accounts only.
"""

import re

from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.urls import reverse

# Phones (not tablets — iPad reports as desktop now). Good enough to route a
# mobile signup to the Welcome modal instead of the desktop toast flow.
_MOBILE_UA = re.compile(
    r"Mobi|Android|iPhone|iPod|IEMobile|BlackBerry|Opera Mini", re.I
)


def _is_mobile(request):
    ua = request.META.get("HTTP_USER_AGENT", "") if request else ""
    return bool(_MOBILE_UA.search(ua))


class AccountAdapter(DefaultAccountAdapter):
    def get_login_redirect_url(self, request):
        """A user still in onboarding step 1 lands on the Logger — UNLESS an explicit
        ``next`` was requested (e.g. the /logger2 taste-pairing sign-up, which sends
        the new member to /canon to see their recommended goals)."""
        from allauth.account.utils import get_next_redirect_url

        nxt = get_next_redirect_url(request)
        if nxt:
            return nxt
        user = getattr(request, "user", None)
        if (
            getattr(user, "is_authenticated", False)
            and getattr(user, "onboarding_state", None) == 1
        ):
            return reverse("logger")
        return super().get_login_redirect_url(request)

    def get_signup_redirect_url(self, request):
        """A brand-new signup (state 1) lands on the Logger too — fresh social
        signups use this hook, not get_login_redirect_url."""
        return self.get_login_redirect_url(request)


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def save_user(self, request, sociallogin, form=None):
        user = super().save_user(request, sociallogin, form=form)
        fields = []
        if user.is_staff or user.is_superuser:
            user.is_staff = False
            user.is_superuser = False
            fields += ["is_staff", "is_superuser"]
        # A phone signup gets the one-time Welcome modal (on /logger) instead of
        # the toast onboarding.
        if _is_mobile(request):
            user.mobile_welcome_pending = True
            fields.append("mobile_welcome_pending")
        if fields:
            user.save(update_fields=fields)
        return user
