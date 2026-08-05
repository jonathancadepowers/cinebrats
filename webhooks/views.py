from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from . import delivery
from .delivery import is_safe_url
from .models import Webhook


@login_required
@require_POST
def webhook_add(request):
    """Add a webhook URL for the current user (validated + capped)."""
    url = (request.POST.get("url") or "").strip()
    if not url:
        messages.error(request, "Enter a webhook URL.")
    elif Webhook.objects.filter(user=request.user).count() >= Webhook.MAX_PER_USER:
        messages.error(
            request, f"You can have at most {Webhook.MAX_PER_USER} webhooks."
        )
    elif not is_safe_url(url):
        messages.error(request, "That URL isn't a reachable public https endpoint.")
    else:
        Webhook.objects.create(user=request.user, url=url)
        messages.success(request, "Webhook added.")
    return redirect("account_settings")


@login_required
@require_POST
def webhook_delete(request, pk):
    """Remove one of the current user's webhooks (owner-scoped)."""
    Webhook.objects.filter(pk=pk, user=request.user).delete()
    messages.success(request, "Webhook removed.")
    return redirect("account_settings")


@login_required
@require_POST
def webhook_test(request, pk):
    """Send a one-off test ping to one of the user's webhooks and report the result
    (owner-scoped). Runs synchronously so the user gets immediate pass/fail; does
    not count against the webhook's failure streak."""
    wh = get_object_or_404(Webhook, pk=pk, user=request.user)
    ok, status, err = delivery.send_test(wh)
    # AJAX (the /settings button): return JSON so the page doesn't reload and the
    # Integrations box stays open. Non-JS fallback keeps the flash + redirect.
    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({"ok": ok, "status": status, "error": err})
    if ok:
        messages.success(request, f"Test ping delivered ({status}).")
    else:
        messages.error(request, f"Test ping failed: {err or status}.")
    return redirect("account_settings")


@login_required
@require_POST
def webhook_toggle(request, pk):
    """Enable/disable one of the current user's webhooks. Re-enabling clears the
    failure streak so it isn't instantly auto-disabled again."""
    wh = get_object_or_404(Webhook, pk=pk, user=request.user)
    wh.enabled = not wh.enabled
    if wh.enabled:
        wh.failure_count = 0
    wh.save(update_fields=["enabled", "failure_count"])
    messages.success(request, "Webhook enabled." if wh.enabled else "Webhook disabled.")
    return redirect("account_settings")
