"""The member's undismissed Letterboxd sync notices, for the toast every page
shows (partials/_sync_toasts.html). Queried only where the tag is used."""

from django import template

from accounts.models import SyncNotice

register = template.Library()


@register.simple_tag(takes_context=True)
def sync_notices(context):
    user = getattr(context.get("request"), "user", None)
    if user is None or not user.is_authenticated:
        return []
    from scoring.scoring import fmt_points

    return [
        {"pk": n.pk, "films": n.films, "points": fmt_points(n.points)}
        for n in SyncNotice.objects.filter(user=user, acknowledged_at__isnull=True)[:1]
    ]
