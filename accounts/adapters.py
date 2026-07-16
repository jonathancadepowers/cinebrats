"""allauth adapters.

Third-party-only sign-in. New social users are ordinary members — never staff,
never superuser — regardless of what a provider sends. /admin access is granted
by hand to explicitly-elevated accounts only.
"""

from allauth.socialaccount.adapter import DefaultSocialAccountAdapter


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def save_user(self, request, sociallogin, form=None):
        user = super().save_user(request, sociallogin, form=form)
        if user.is_staff or user.is_superuser:
            user.is_staff = False
            user.is_superuser = False
            user.save(update_fields=["is_staff", "is_superuser"])
        return user
