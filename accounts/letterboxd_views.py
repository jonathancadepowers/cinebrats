"""/letterboxd/ — the page every Letterboxd outreach link points at (piece 3 of
docs/growth/letterboxd-flow.md).

Built for one visitor: someone who already keeps a Letterboxd log. One way
in: upload the export (the wizard's own ``onboarding_letterboxd_stash``),
parked until there is an account exactly as the sign-up wizard parks one
(``accounts.PendingLetterboxdImport``), under an opaque token the browser
keeps. A username is not asked for here: the diary feed carries only the last
fifty or so entries, so the figure it gave undersold everyone. After sign-in
the member comes back to ``/letterboxd/?welcome=1``, which claims the token,
waits for the import (``letterboxd_welcome_status``), offers to keep it in
sync with their username (the /settings connect, ``letterboxd_connect``),
then opens the goal offer on their page's Canon tab.
"""

from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .models import LetterboxdConnection, LetterboxdImport, PendingLetterboxdImport

WELCOME_WINDOW = timedelta(hours=2)
# A username parked at sign-up (by the landing page's old Connect box, before
# it was removed) whose feed never came through stops being waited for after
# this long.
CONNECT_WAIT = timedelta(seconds=90)
EXAMPLE_SETTING = "letterboxd_example_member"


def _example_card():
    """The share card of the member named by the ``letterboxd_example_member``
    Setting (a username, by their consent), or ``None``: never a private
    profile, and nothing when the Setting is blank."""
    from django.contrib.auth import get_user_model

    from ops.models import Setting

    slug = (Setting.get(EXAMPLE_SETTING, "") or "").strip()
    if not slug:
        return None
    member = (
        get_user_model()
        .objects.filter(profile_slug=slug, profile_private=False)
        .only("profile_slug")
        .first()
    )
    if member is None:
        return None
    return {
        "image": f"/{member.profile_slug}/card.png",
        "url": f"/{member.profile_slug}/",
    }


def letterboxd_landing(request):
    """Public: the landing page. A signed-in member is finishing a sign-up
    from here (``?welcome=1``) or has nothing to do on it, and is sent to
    their Letterboxd settings."""
    from ops.seo import page_seo
    from scoring.scoring import catalog_stats

    if request.user.is_authenticated:
        if request.GET.get("welcome") == "1":
            return render(request, "letterboxd_welcome.html", {})
        return redirect("/settings/#data-import")
    return render(
        request,
        "letterboxd.html",
        {
            "seo": page_seo(request, "letterboxd"),
            "film_count": catalog_stats()["film_count"],
            "example": _example_card(),
            "next_url": "/letterboxd/?welcome=1",
        },
    )


@login_required
@require_POST
def letterboxd_notice_ack(request, pk):
    """Member-only: dismiss the "Synced N films from Letterboxd" toast."""
    from .models import SyncNotice

    SyncNotice.objects.filter(pk=pk, user=request.user).update(
        acknowledged_at=timezone.now()
    )
    return JsonResponse({"ok": True})


@login_required
@require_GET
def letterboxd_welcome_status(request):
    """Member-only: where the Letterboxd history just claimed at sign-up has
    got to — the export import and the diary connection — so the welcome page
    knows when the member's score is ready. ``done`` once both are."""
    user = request.user
    since = timezone.now() - WELCOME_WINDOW
    run = (
        LetterboxdImport.objects.filter(user=user, created_at__gte=since)
        .order_by("-created_at")
        .first()
    )
    claimed = (
        PendingLetterboxdImport.objects.filter(claimed_by=user, claimed_at__gte=since)
        .exclude(sync_username="")
        .order_by("-claimed_at")
        .first()
    )
    conn = LetterboxdConnection.objects.filter(user=user).first()
    import_done = run is None or run.status in (
        LetterboxdImport.Status.COMPLETED,
        LetterboxdImport.Status.FAILED,
    )
    if claimed is None:
        conn_done = True
    elif conn is not None:
        conn_done = bool(conn.last_synced_at) or conn.status != conn.Status.ACTIVE
    else:
        conn_done = timezone.now() - claimed.claimed_at > CONNECT_WAIT
    done = import_done and conn_done
    answer = {
        "ok": True,
        "done": done,
        "imported": run.imported if run else 0,
        "total": run.total if run else 0,
        "synced": conn.films_synced if conn else 0,
        "username": conn.username if conn else "",
    }
    if done:
        # The page was rendered before the films arrived, so its top bar still
        # reads the score from then: hand it the real one to roll up to.
        from scoring.scoring import fmt_points, user_score

        score, pct = user_score(user)
        answer.update(score=fmt_points(score), pct=f"{pct}%")
    return JsonResponse(answer)
