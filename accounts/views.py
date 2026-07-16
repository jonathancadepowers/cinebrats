import json

from allauth.socialaccount.models import SocialAccount
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Avg, Count, Max, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.generic import TemplateView

from accounts.models import Goal, UserFilm
from catalog.models import Collection, CollectionFilm, Film
from catalog.tmdb import hydrate_favorites
from scoring.scoring import catalog_stats, user_score

# Social providers CineBrats supports, in display order.
SOCIAL_PROVIDERS = [("google", "Google"), ("apple", "Apple")]
PROFILE_HEADER_DEFAULT = "A Record of My Cinephilia"


class MemberHomeView(LoginRequiredMixin, TemplateView):
    """The signed-in home at /home. Anonymous visitors are bounced to the
    marketing landing (/) to sign in."""

    template_name = "member_home.html"
    login_url = "/"


# "All films watched" grouped into resonance bands (high → low). Each band has
# a name, a range label (higher number first), and a brand-aligned color set
# (tile bg / text / mosaic bed). Bounds: lower inclusive, upper exclusive (top
# band includes 1.0). Quartered — easy to retune here.
_RATING_BANDS = [
    # (lo, hi, phrase, range, tile_bg, text, bed, pattern) — Deep is white; the
    # other three share one off-white, differentiated by a subtle tile pattern.
    (0.75, 1.001, "Deep Resonance",   "1.00 – 0.75", "#eee4c7", "#1a1712", "#d8ca9e", "cross"),
    (0.50, 0.75,  "Strong Resonance", "0.75 – 0.50", "#f2f0ea", "#1a1712", "#d3d0ca", "grid"),
    (0.25, 0.50,  "Faint Resonance",  "0.50 – 0.25", "#f2f0ea", "#1a1712", "#d3d0ca", "hatch"),
    (0.00, 0.25,  "Little Resonance", "0.25 – 0.00", "#f2f0ea", "#1a1712", "#d3d0ca", "dots"),
]


@method_decorator(ensure_csrf_cookie, name="dispatch")
class ProfileView(TemplateView):
    """A cinephile's public profile at /<profile_slug>. Viewable by anyone —
    it's a shareable page. 404s on an unknown slug. ``ensure_csrf_cookie`` so
    the shared film modal's log/rate POST works when opened from here."""

    template_name = "profile.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        User = get_user_model()
        profile = get_object_or_404(User, profile_slug=self.kwargs["slug"])

        score, pct = user_score(profile)
        max_score = catalog_stats()["max_score"]
        seen_ids = set(
            UserFilm.objects.filter(user=profile).values_list("film_id", flat=True)
        )
        # Each film's centrality = its count of real (non-honorable) memberships.
        cent_map = dict(
            Film.objects.annotate(
                k=Count("memberships", filter=Q(memberships__is_honorable_mention=False))
            ).values_list("id", "k")
        )
        completed = 0
        completed_collections = []
        for col in Collection.objects.select_related("lens").order_by("name"):
            members = list(
                col.memberships.filter(is_honorable_mention=False).select_related("film")
            )
            member_ids = {m.film_id for m in members}
            if not member_ids or not (member_ids <= seen_ids):
                continue
            completed += 1
            # Points from seeing the whole Collection = Σ √centrality over members.
            points = sum(cent_map.get(fid, 1) ** 0.5 for fid in member_ids)
            n = len(members)
            # Max 5 posters; if the Collection has fewer than 5 films, show 4.
            limit = 5 if n >= 5 else 4
            posters = [m.film.poster_url for m in members if m.film.poster_url][:limit]
            completed_at = UserFilm.objects.filter(
                user=profile, film_id__in=member_ids
            ).aggregate(d=Max("created_at"))["d"]
            lens_name = col.lens.name
            years = [m.film.release_date.year for m in members if m.film.release_date]
            if years and min(years) != max(years):
                span = f"{min(years)}–{max(years)}"
            elif years:
                span = str(years[0])
            else:
                span = "—"
            completed_collections.append({
                "name": col.name,
                "slug": col.slug,
                "lens": lens_name[:-1] if lens_name.endswith("s") else lens_name,
                "date": completed_at,
                "film_count": n,
                "years": span,
                "points": f"{points:.2f}",
                "posters": posters,
            })

        # One mosaic tile per goal (goals map to collections), with the user's
        # completion % of that collection. Ordered by name to match /canon.
        # Suppressed entirely if the user has turned Goals off.
        goal_tiles = []
        goal_qs = (
            Goal.objects.filter(user=profile)
            .select_related("collection")
            .order_by("collection__name")
            if profile.goals_enabled else Goal.objects.none()
        )
        for i, g in enumerate(goal_qs, 1):
            col = g.collection
            member_ids = set(
                col.memberships.filter(is_honorable_mention=False)
                .values_list("film_id", flat=True)
            )
            pct = round(100 * len(member_ids & seen_ids) / len(member_ids)) if member_ids else 0
            goal_tiles.append({
                "num": i, "name": col.name, "slug": col.slug,
                "icon_svg": col.icon_svg, "pct": pct,
            })

        # Every watched film, bucketed into resonance bands (high → low). Only
        # non-empty bands are shown.
        # film_id -> collection names it belongs to (for the modal's "Collections:")
        film_collections = {}
        for cf in (
            CollectionFilm.objects.filter(is_honorable_mention=False)
            .select_related("collection")
        ):
            film_collections.setdefault(cf.film_id, []).append(cf.collection.name)

        buckets = [[] for _ in _RATING_BANDS]
        for uf in (
            UserFilm.objects.filter(user=profile)
            .select_related("film")
            .order_by("-rating", "film__title")
        ):
            r = float(uf.rating)
            for bi, band in enumerate(_RATING_BANDS):
                if band[0] <= r < band[1]:
                    f = uf.film
                    buckets[bi].append({
                        "film_id": f.id,
                        "title": f.title,
                        "poster": f.poster_url,
                        "rating": f"{uf.rating:.2f}",
                        # full payload so the shared film modal can populate
                        "alt": f.alternate_title or "",
                        "director": f.director or "",
                        "country": f.country or "",
                        "year": f.release_date.year if f.release_date else "",
                        "centrality": cent_map.get(f.id, 1),
                        "tmdb_url": f.tmdb_url,
                        "reviews_url": f.reviews_url,
                        "trailer_url": f.trailer_search_url,
                        "analysis_url": f.analysis_search_url,
                        "watch_url": f.watch_url,
                        "collections_json": json.dumps(
                            film_collections.get(f.id, []), ensure_ascii=False
                        ),
                    })
                    break
        watched_groups = []
        for bi, films in enumerate(buckets):
            if not films:
                continue
            _lo, _hi, phrase, rng, bg, text, bed, pattern = _RATING_BANDS[bi]
            watched_groups.append({
                "phrase": phrase, "range": rng, "bg": bg, "text": text,
                "bed": bed, "pattern": pattern, "films": films,
            })

        ctx.update({
            "profile_user": profile,
            "display_name": profile.get_full_name() or profile.profile_slug,
            "handle": profile.profile_slug,
            "profile_header": profile.profile_header or PROFILE_HEADER_DEFAULT,
            "score": f"{score:.2f}",
            "max_score": f"{max_score:.2f}",
            "films_count": len(seen_ids),
            "collections_completed": completed,
            "cinematic_aesthetic": profile.cinematic_aesthetic,
            "goal_tiles": goal_tiles,
            "completed_collections": completed_collections,
            # for the shared film modal's "my avg rating" marker
            "rating_count": len(seen_ids),
            "rating_avg": (
                f"{UserFilm.objects.filter(user=profile).aggregate(a=Avg('rating'))['a']:.2f}"
                if seen_ids else None
            ),
            # Every film the user has seen, as a rating-tinted mosaic tile.
            "watched_groups": watched_groups,
            # Live TMDB hydration (server-side cached) of the user's pinned
            # favorites. Never raises: unresolvable ids are simply dropped.
            "favorites": hydrate_favorites(profile.fav_films or []),
        })
        return ctx


@login_required(login_url="/")
def my_profile(request):
    """/profile → the signed-in user's own public page at /<their-slug>."""
    return redirect("profile", slug=request.user.profile_slug)


@login_required(login_url="/")
def account_settings(request):
    """/settings — account-level preferences. One page, several small forms
    distinguished by a hidden ``form`` field."""
    user = request.user
    if request.method == "POST":
        which = request.POST.get("form")
        if which == "name":
            user.first_name = request.POST.get("first_name", "").strip()[:150]
            user.last_name = request.POST.get("last_name", "").strip()[:150]
            user.save(update_fields=["first_name", "last_name"])
            messages.success(request, "Name updated.")
        elif which == "header":
            field = user._meta.get_field("profile_header")
            user.profile_header = request.POST.get("profile_header", "").strip()[
                : field.max_length
            ]
            user.save(update_fields=["profile_header"])
            messages.success(request, "Profile header updated.")
        elif which == "goals":
            user.goals_enabled = request.POST.get("goals_enabled") == "on"
            user.save(update_fields=["goals_enabled"])
            messages.success(
                request,
                "Goals enabled." if user.goals_enabled else "Goals disabled.",
            )
        return redirect("account_settings")

    connected = {sa.provider: sa for sa in SocialAccount.objects.filter(user=user)}
    social_rows = []
    for pid, label in SOCIAL_PROVIDERS:
        sa = connected.get(pid)
        detail = ""
        if sa:
            detail = (sa.extra_data.get("email") or sa.extra_data.get("name")
                      or sa.uid or "")
        social_rows.append({
            "id": pid,
            "label": label,
            "connected": sa is not None,
            "detail": detail,
            "since": sa.date_joined if sa else None,
            "connect_url": f"/accounts/{pid}/login/?process=connect",
        })

    return render(request, "settings.html", {
        "profile_header_default": PROFILE_HEADER_DEFAULT,
        "profile_header_max": user._meta.get_field("profile_header").max_length,
        "social_rows": social_rows,
        "single_login": sum(1 for r in social_rows if r["connected"]) <= 1,
    })
