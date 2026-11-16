"""Public site statistics.

``member_count`` answers one question without an account: how many people have
registered. The body is a single integer on purpose — the count is public,
nothing else about the members is, so nothing must be added here in passing.
"""

from django.contrib.auth import get_user_model
from django.http import JsonResponse
from django.views.decorators.http import require_GET


@require_GET
def member_count(request):
    """A bare integer — every registered account, whatever its state."""
    resp = JsonResponse(get_user_model().objects.count(), safe=False)
    # Short, so a sign-up shows within a minute, but long enough that the edge
    # absorbs anything polling it.
    resp["Cache-Control"] = "public, max-age=60"
    return resp
