"""allauth adapters.

Third-party-only sign-in. New social users are ordinary members — never staff,
never superuser — regardless of what a provider sends. /admin access is granted
by hand to explicitly-elevated accounts only.
"""

from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.urls import reverse


class AccountAdapter(DefaultAccountAdapter):
    def get_login_redirect_url(self, request):
        """A user still in onboarding step 1 always lands on the Logger."""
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
        if user.is_staff or user.is_superuser:
            user.is_staff = False
            user.is_superuser = False
            user.save(update_fields=["is_staff", "is_superuser"])
        return user
