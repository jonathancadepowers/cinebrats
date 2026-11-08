"""allauth adapters.

Third-party-only sign-in. New social users are ordinary members — never staff,
never superuser — regardless of what a provider sends. /admin access is granted
by hand to explicitly-elevated accounts only.
"""

import contextlib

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
    def populate_user(self, request, sociallogin, data):
        """Google and Apple both hand over a given/family name; allauth would
        store them. A member is known by their username alone, so the names
        are dropped here, before the account is ever written. The username
        itself is minted from the email on save (``User.save``)."""
        user = super().populate_user(request, sociallogin, data)
        user.first_name = ""
        user.last_name = ""
        return user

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

    def on_authentication_error(
        self, request, provider, error=None, exception=None, extra_context=None
    ):
        """Surface a failed social sign-in to admins so a later "clicked Google —
        didn't finish" can be diagnosed: this hook fires when the user returned to
        our callback but the cycle failed — either a real technical error (token
        exchange, state mismatch, provider misconfig → warning) or the user
        declining at the provider (cancelled/denied → info). Pure abandonment,
        where the user never comes back to our callback, can't reach this hook by
        nature, so it stays invisible. Best-effort: never let logging disturb the
        (already-failing) auth flow."""
        with contextlib.suppress(Exception):
            from allauth.socialaccount.providers.base.constants import AuthError

            from ops.models import InfraNotification

            pid = getattr(provider, "id", provider)
            benign = error in (AuthError.CANCELLED, AuthError.DENIED)
            detail = f"provider={pid} · error={error}"
            if exception is not None:
                detail += f" · {type(exception).__name__}: {exception}"
            InfraNotification.push(
                f"Social sign-in {'declined by user' if benign else 'error'}: {pid}",
                detail,
                source="oauth",
                level=InfraNotification.Level.INFO
                if benign
                else InfraNotification.Level.WARNING,
            )
        return super().on_authentication_error(
            request,
            provider,
            error=error,
            exception=exception,
            extra_context=extra_context,
        )
