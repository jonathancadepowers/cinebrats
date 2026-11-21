"""/letterboxd/ — the page every Letterboxd outreach link points at (piece 3 of
docs/growth/letterboxd-flow.md).

Built for one visitor: someone who already keeps a Letterboxd log. Two ways
in, both parked until there is an account, exactly as the sign-up wizard parks
an export (``accounts.PendingLetterboxdImport``): upload the export (the
wizard's own ``onboarding_letterboxd_stash``), or connect a username (its
diary feed read once to check it, ``letterboxd_guest_connect``). The browser
keeps one opaque token for both. After sign-in the member comes back to
``/letterboxd/?welcome=1``, which claims the token, waits for the import and
the first sync (``letterboxd_welcome_status``), then opens the goal offer on
their page's Canon tab.
"""

import contextlib
from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .letterboxd_sync import ConnectError, check_username, projected_standing
from .models import LetterboxdConnection, LetterboxdImport, PendingLetterboxdImport

CONNECTS_PER_IP_PER_HOUR = 10
WELCOME_WINDOW = timedelta(hours=2)
# A username claimed at sign-up whose feed never came through (gone since it
# was checked) stops being waited for after this long.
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


@require_POST
def letterboxd_guest_connect(request):
    """Public: check a Letterboxd username (one read of its diary feed) and
    park it for sign-up, beside an export already parked under ``token``. A
    per-network hourly cap is the backstop, as on the export stash."""
    from ops.net import client_ip

    key = f"lb_connect_ip_{client_ip(request)}"
    if (cache.get(key) or 0) >= CONNECTS_PER_IP_PER_HOUR:
        return JsonResponse(
            {
                "ok": False,
                "error": "Too many tries from this connection. Try again later.",
            },
            status=429,
        )
    with contextlib.suppress(Exception):
        cache.set(key, (cache.get(key) or 0) + 1, 60 * 60)
    try:
        username, entries = check_username(request.POST.get("username"))
    except ConnectError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    from .letterboxd import stash_username

    row = stash_username(username, request.POST.get("token"))
    standing = projected_standing(entries)
    return JsonResponse(
        {
            "ok": True,
            "token": row.token,
            "username": username,
            "entries": len(entries),
            "canon_films": standing["seen"],
            "score": standing["score"],
        }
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
    return JsonResponse(
        {
            "ok": True,
            "done": import_done and conn_done,
            "imported": run.imported if run else 0,
            "total": run.total if run else 0,
            "synced": conn.films_synced if conn else 0,
            "username": conn.username if conn else "",
        }
    )
