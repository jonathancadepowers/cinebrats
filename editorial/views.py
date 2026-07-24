"""Write-side endpoints for the public Editorial Voting panel (member-only).

Vote and revoke work over fetch (X-Requested-With): they return the re-rendered
panel partial so it swaps in place (no reload / flicker). A plain form POST (no
JS) still works via redirect.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import Nomination, Poll, Vote
from .services import voting_panel

# Back to the voting panel, with its anchor so a no-JS redirect lands on it.
_BACK = "/community/#editorial"
_SUGGEST_SLUG = "suggest-new-collections"


def _is_ajax(request):
    return request.headers.get("x-requested-with") == "XMLHttpRequest"


def _panel_response(request):
    """Re-render the voting panel body (for an in-place fetch swap)."""
    ctx = voting_panel(request.user)
    ctx["guide_suggest_slug"] = _SUGGEST_SLUG
    html = render_to_string("partials/_voting_panel.html", ctx, request=request)
    return HttpResponse(html)


def _reject(request, msg):
    """A vote couldn't be cast (no open poll / off-ballot): re-render the panel on
    AJAX, else flash + redirect."""
    if _is_ajax(request):
        return _panel_response(request)
    messages.error(request, msg)
    return redirect(_BACK)


@login_required
@require_POST
def cast_vote(request):
    poll = Poll.current()
    if poll is None:
        return _reject(request, "Voting isn't open right now.")
    # The nomination must be on this round's ballot.
    nom = (
        poll.nominations.select_related("type")
        .filter(pk=request.POST.get("nomination"))
        .first()
    )
    if nom is None:
        return _reject(request, "That nomination isn't up for voting.")
    try:
        # Savepoint so a duplicate-vote IntegrityError rolls back cleanly without
        # poisoning the surrounding transaction.
        with transaction.atomic():
            vote = Vote.objects.create(
                user=request.user,
                nomination=nom,
                type=nom.type,
                poll=poll,
                month_start=poll.month,
                voted_at=timezone.now(),
            )
        from . import tracking

        tracking.on_vote(vote)  # feed: "You voted for X in <Month Year>'s … voting."
        ok, msg = True, f"Voted for “{nom.name}.” One vote per type each month."
    except IntegrityError:
        # unique(user, type, poll): already voted in this type this round.
        ok, msg = (
            False,
            (
                f"You’ve already voted in {nom.type.name} this month — remove that "
                "vote to change it."
            ),
        )
    if _is_ajax(request):
        return _panel_response(request)
    (messages.success if ok else messages.error)(request, msg)
    return redirect(_BACK)


@login_required
@require_POST
def revoke_vote(request):
    # Revoking is per type: remove this member's vote in the clicked nomination's
    # Lens type for the current round (freeing that type's vote to re-cast).
    poll = Poll.current()
    nom = get_object_or_404(
        Nomination.objects.select_related("type"), pk=request.POST.get("nomination")
    )
    deleted = 0
    if poll is not None:
        deleted, _ = Vote.objects.filter(
            user=request.user, type=nom.type, poll=poll
        ).delete()
    if deleted:
        from . import tracking

        tracking.on_revoke(request.user.id, nom.type_id, poll.month)  # drop the event
    if _is_ajax(request):
        return _panel_response(request)
    if deleted:
        messages.success(request, f"Removed your {nom.type.name} vote.")
    else:
        messages.info(request, "You have no vote to remove there.")
    return redirect(_BACK)
