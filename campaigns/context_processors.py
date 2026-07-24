from .models import Campaign


def campaigns_badge(request):
    """Expose the count of campaigns awaiting staff action (PASSED → needs
    enacting) to the admin console nav. Scoped to `/admin/` staff requests — a
    no-op (and no query) everywhere else."""
    if not request.path.startswith("/admin/"):
        return {}
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and user.is_staff):
        return {}
    return {
        "campaigns_needs_action": Campaign.objects.filter(
            status=Campaign.Status.PASSED
        ).count()
    }
