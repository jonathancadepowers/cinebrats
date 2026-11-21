"""A new account is linked to the browser it signed up in.

Google, Apple and the email link all fire allauth's ``user_signed_up``, so this
one receiver covers every way in. An email link opened in another browser links
whatever visitor that browser has, which is the honest answer. The middleware
also links an unlinked visitor on any signed-in page view (a member's second
device); neither ever moves a visitor to a different member."""

import logging

from allauth.account.signals import user_signed_up
from django.dispatch import receiver

log = logging.getLogger(__name__)


@receiver(user_signed_up)
def link_signup_to_visitor(request, user, **kwargs):
    if request is None:
        return
    try:
        from . import recording
        from .models import Visitor

        if recording.tracking_off(request):
            return
        vid = recording.cookie_vid(request)
        if vid:
            recording.link(Visitor.objects.filter(vid=vid).first(), user)
    except Exception:
        log.exception("analytics: sign-up not linked for user %s", user.pk)
