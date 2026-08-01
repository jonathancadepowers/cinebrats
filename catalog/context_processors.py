"""Template context available to every page."""

import random

from django.conf import settings
from django.templatetags.static import static


def analytics(request):
    """Umami analytics config for the tracker snippet. A blank website id keeps
    the tracker (and all event calls) inert — so nothing loads until configured."""
    # One-shot conversion flag: set by the user_signed_up signal, popped here so
    # the `signed_up` event fires exactly once on the first page after signup.
    just_signed_up = False
    session = getattr(request, "session", None)
    if session is not None:
        just_signed_up = bool(session.pop("cb_signed_up", False))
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
    name = user.get_full_name() or user.email or user.get_username()
    parts = [p for p in name.replace("@", " ").replace(".", " ").split() if p]
    ctx.update(
        {
            "user_score": fmt_points(score),
            "user_pct": f"{pct}%",
            "user_max": fmt_points(max_score),
            "user_initials": "".join(p[0] for p in parts[:2]).upper() or "?",
        }
    )
    return ctx
