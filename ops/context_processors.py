from ops.models import InfraNotification


def infra_badge(request):
    """Expose the unreviewed infra-notification count to the admin console nav so
    staff see a live alert badge. Scoped to `/admin/` staff requests only — it's a
    no-op (and runs no query) on the public site."""
    if not request.path.startswith("/admin/"):
        return {}
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and user.is_staff):
        return {}
    return {
        "infra_unreviewed": InfraNotification.objects.filter(
            status=InfraNotification.Status.NEW
        ).count()
    }


def config_health_badge(request):
    """Expose the count of missing SEEDED config to the admin nav. Scoped to
    `/admin/` staff requests only. Counts only seeded requirements (cheap
    `exists()` checks that must be present in every environment) — not per-env
    secrets like LLM keys, which are legitimately absent in dev/CI and would keep
    the badge permanently lit. Never runs on the public site."""
    if not request.path.startswith("/admin/"):
        return {}
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and user.is_staff):
        return {}
    try:
        from ops.config_manifest import SEEDED, requirements

        missing = sum(
            1 for r in requirements() if r.kind == SEEDED and not r.evaluate()[0]
        )
    except Exception:  # a badge must never break the admin console
        return {}
    return {"config_missing": missing}
