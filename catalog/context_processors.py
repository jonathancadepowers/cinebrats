"""Template context available to every page."""

import random

from django.conf import settings
from django.templatetags.static import static
from django.utils import timezone

# How recently the account must have been created to arm the signed_up conversion
# event. Covers the OAuth round-trip + the paired /canon reload; the client fires
# once (per-user localStorage guard) within this window.
SIGNUP_WINDOW_SECONDS = 180


def analytics(request):
    """Umami analytics config for the tracker snippet. A blank website id keeps
    the tracker (and all event calls) inert — so nothing loads until configured."""
    # Arm the `signed_up` conversion when the logged-in account was created moments
    # ago. Keyed off date_joined (stamped at creation) rather than a signal/session
    # flag, which proved fragile across the OAuth redirect + guest-import reload. A
    # per-user localStorage guard (base.html) makes it fire exactly once.
    just_signed_up = False
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        dj = getattr(user, "date_joined", None)
        if (
            dj is not None
            and (timezone.now() - dj).total_seconds() < SIGNUP_WINDOW_SECONDS
        ):
            just_signed_up = True
    # Legacy backup: also honor the one-shot session flag if a signal set it.
    session = getattr(request, "session", None)
    if session is not None and session.pop("cb_signed_up", False):
        just_signed_up = True
    return {
        "umami_website_id": settings.UMAMI_WEBSITE_ID,
        "umami_src": settings.UMAMI_SRC,
        "just_signed_up": just_signed_up,
    }


# Public-domain film clips shown as a moving sliver in the top rail. One is
# picked at random per page load. Add more paths (under static/) to widen the
# rotation.
RAIL_CLIPS = [
    "media/popeye.mp4",
    "media/trip-to-the-moon.mp4",
]


def rail_media(request):
    return {"rail_video": static(random.choice(RAIL_CLIPS)) if RAIL_CLIPS else ""}


def site_notice(request):
    """The persistent beta notice (partials/_beta_notice.html) links "More info" to
    the "new features" Q/A on /guide (falling back to the first Q/A). Cache the slug
    so this doesn't add a query to every page render (FAQs change rarely)."""
    from django.core.cache import cache

    slug = cache.get("cb_beta_faq_slug")
    if slug is None:
        from ops.models import Faq

        visible = Faq.objects.filter(hidden=False).order_by("order", "id")
        faq = (
            visible.filter(question__icontains="new features").first()
            or visible.first()
        )
        slug = faq.slug if faq and faq.slug else ""
        cache.set("cb_beta_faq_slug", slug, 600)
    return {"first_faq_slug": slug}


# --- Top-bar chrome (shared by every page via base.html) -------------------

# Decorative "movie barcode": a fixed (seeded) stripe pattern, computed once.
_BARCODE = None


def _barcode():
    global _BARCODE
    if _BARCODE is None:
        rnd = random.Random(11)
        _BARCODE = [round(rnd.uniform(0.05, 0.3), 2) for _ in range(110)]
    return _BARCODE


def top_bar(request):
    """Data for the site-wide top bar: the logged-in user's live Cinephilia
    Score (film points across everything they've seen, and its share of the
    current catalog maximum), avatar initials, and the decorative barcode.
    Available on every page so any template extending base.html renders the bar.
    """
    from scoring.scoring import catalog_stats, fmt_points, user_score

    user = getattr(request, "user", None)
    authed = bool(user and user.is_authenticated)
    ctx = {"barcode_stripes": _barcode(), "show_progress": authed}
    if not authed:
        return ctx

    score, pct = user_score(user)
    max_score = catalog_stats()["max_score"]
    # The avatar initials come from the username, the member's only name.
    parts = [p for p in user.profile_slug.replace("-", " ").split() if p]
    ctx.update(
        {
            "user_score": fmt_points(score),
            "user_pct": f"{pct}%",
            "user_max": fmt_points(max_score),
            "user_initials": "".join(p[0] for p in parts[:2]).upper() or "?",
        }
    )
    return ctx


def feature_flags(request):
    """Front-end feature switches. ``show_community_features`` gates every visible
    surface of campaigns + the monthly editorial poll; the backend (models, views,
    jobs, /admin) is untouched, so this is a display switch, not a teardown."""
    from django.conf import settings as dj_settings

    return {
        "show_community_features": dj_settings.SHOW_COMMUNITY_FEATURES,
        "show_tracking_feed": dj_settings.SHOW_TRACKING_FEED,
    }
