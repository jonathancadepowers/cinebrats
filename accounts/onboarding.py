"""/onboarding — the five-step sign-up wizard.

A brand-new visitor lands here logged out and works through four steps (Taste,
Top Ten, Letterboxd import, Sign up) entirely in the browser —
each step's picks are held in ``localStorage`` (mirroring the guest-mode
Logger's ``CBGuest`` pattern, but under its own key so the two never collide),
and nothing touches the database until the account-creation moment at the very
end. That single flush is ``catalog.views.guest_import`` — already built for
the guest Logger, extended (see ``catalog.views.apply_guest_import``) to also
accept the Taste answers, Top Ten and profile basics this wizard collects.

An already-signed-in visitor can also open ``/onboarding/`` (e.g. a member who
never finished it) — the page then reads their real saved answers instead of
starting blank, and each step's "Continue" writes straight to the account via
the same ``guest_import`` endpoint rather than queuing in ``localStorage``,
since ``apply_guest_import`` is safe/additive either way.

The Letterboxd-import step works before the account exists: the export is
parsed and parked server-side (``onboarding_letterboxd_stash`` →
``accounts.PendingLetterboxdImport``), scored against the canon on the spot,
and claimed at sign-up by ``apply_guest_import`` — the same import path
``/settings`` uses (``accounts.views.letterboxd_import_*``). The final step
is the account itself (Google / Apple / magic-link email); every route returns
to ``/onboarding/`` so the flush can hand the wizard's state to the new
account, after which the member is sent to their homepage.
"""

import contextlib
import json
import time

from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_GET, require_POST
from django_countries import countries

from accounts import avatars
from accounts.models import MIN_BIRTH_YEAR, TasteQuestion
from accounts.views import (
    MIN_AGE,
    TASTE_ROW,
    TOP_TEN,
    _fav_slots,
    _taste_rows,
)
from catalog.models import Collection, Film
from catalog.taste import COLLECTION_TYPES, FOREIGN_CHOICES, decade_labels
from catalog.tmdb import movie_basics, search_movie, search_person
from ops.seo import page_seo
from scoring.scoring import catalog_stats, fmt_points, get_canon_index

# Minimum query length before either search endpoint hits TMDB — matches the
# equivalent authenticated endpoints (accounts.views.favorites_search/person_search).
_SEARCH_MIN_QUERY = 2

# The badge band on the landing page is a showcase, not a record: the plates are
# struck with an invented member so no real profile is ever on display there.
DEMO_BADGE_MEMBER = "Sam Okonkwo"
DEMO_BADGE_PROFILE = "cinebrats.com/samo"

# Step 5's pairing call, keyed to the session — the LLM-cost backstop for a
# public endpoint that also does up to 10 TMDB resolutions per call.
_PAIR_WINDOW_SECS = 3600
_PAIR_MAX_PER_WINDOW = 6


# Step 1 (Taste) shows all 12 questions at once, but only one is unveiled/
# answerable at a time (see the "one-at-a-time reveal" JS in onboarding.html) —
# grouped here purely so the template can lay them out in rows of TASTE_GROUP_SIZE.
TASTE_GROUP_SIZE = 3

# Each veiled taste card shows a small icon hinting at its question — a purely
# cosmetic per-onboarding-page touch, so it lives here rather than on the
# shared _taste_rows() that /settings' Taste editor also uses. Keyed by the
# exact seeded question text (accounts/migrations 0039 + 0045); an unmatched
# question (e.g. a future admin-added one) falls back to a plain film-strip.
_TASTE_ICONS = {
    "The single best film I've ever seen": (
        '<polygon points="12 3 14.5 9 21 9.5 16 13.8 17.5 20 12 16.5 '
        '6.5 20 8 13.8 3 9.5 9.5 9"/>'
    ),
    "My favorite director of all time": (
        '<rect x="2" y="7" width="13" height="10" rx="2"/><path d="M15 10l6-3v10l-6-3z"/>'
    ),
    "The film I've seen more than any other": (
        '<path d="M17 2l4 4-4 4"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/>'
        '<path d="M7 22l-4-4 4-4"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/>'
    ),
    "The one film that explains who I am": (
        '<circle cx="12" cy="8" r="3"/><path d="M6 20c0-3.3 2.7-6 6-6s6 2.7 6 6"/>'
        '<circle cx="12" cy="12" r="9"/>'
    ),
    "The film I saw way too young to handle": (
        '<path d="M12 3l10 18H2z"/><line x1="12" y1="9" x2="12" y2="14"/>'
        '<circle cx="12" cy="17" r=".6" fill="currentColor" stroke="none"/>'
    ),
    "The under-seen film I push on everyone": (
        '<path d="M3 9v6h4l7 5V4L7 9H3z"/><path d="M17 8a4 4 0 0 1 0 8"/>'
    ),
    "The film I was wrong about the first time": (
        '<path d="M3 12a9 9 0 1 0 3-6.7"/><polyline points="3 4 3 9 8 9"/>'
    ),
    "The masterpiece I've never connected with": (
        '<path d="M9 15l-3 3a2.8 2.8 0 1 1-4-4l3-3"/>'
        '<path d="M15 9l3-3a2.8 2.8 0 1 0-4-4l-3 3"/>'
        '<line x1="16" y1="8" x2="12" y2="12" stroke-dasharray="1 3"/>'
    ),
    "The film I love but won't watch again": (
        '<path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.6l-1-1a5.5 5.5 0 0 0-7.8 7.8l1 1L12 21l7.8-7.6 1-1a5.5 5.5 0 0 0 0-7.8z"/>'
        '<line x1="4" y1="4" x2="20" y2="20"/>'
    ),
    "The famous film I still haven't seen": (
        '<path d="M17.94 17.94A10.9 10.9 0 0 1 12 20c-7 0-11-8-11-8a18.4 18.4 0 0 1 5.06-5.94"/>'
        '<path d="M9.9 4.24A10.9 10.9 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/>'
        '<path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/><line x1="2" y1="2" x2="22" y2="22"/>'
    ),
    "The film I've argued about the most": (
        '<path d="M21 11.5a8.38 8.38 0 0 1-8.5 8.4 8.5 8.5 0 0 1-4-1L3 20l1.3-4a8.4 '
        '8.4 0 0 1-1-4A8.38 8.38 0 0 1 11.8 3.5a8.5 8.5 0 0 1 8.7 8z"/>'
        '<line x1="8" y1="10" x2="8.01" y2="10"/><line x1="12" y1="10" x2="12.01" y2="10"/>'
        '<line x1="16" y1="10" x2="16.01" y2="10"/>'
    ),
    "The film that taught me how to watch films": (
        '<path d="M9 18h6"/><path d="M10 22h4"/>'
        '<path d="M12 2a7 7 0 0 0-4 12.7c.6.5 1 1.2 1 2.3h6c0-1.1.4-1.8 1-2.3A7 7 0 0 0 12 2z"/>'
    ),
}
_DEFAULT_TASTE_ICON = (
    '<rect x="2.5" y="2.5" width="19" height="19" rx="2"/>'
    '<line x1="7" y1="2.5" x2="7" y2="21.5"/><line x1="17" y1="2.5" x2="17" y2="21.5"/>'
    '<line x1="2.5" y1="7" x2="7" y2="7"/><line x1="2.5" y1="12" x2="7" y2="12"/>'
    '<line x1="2.5" y1="17" x2="7" y2="17"/><line x1="17" y1="7" x2="21.5" y2="7"/>'
    '<line x1="17" y1="12" x2="21.5" y2="12"/><line x1="17" y1="17" x2="21.5" y2="17"/>'
)


def _annotate_taste_groups(rows):
    """Add ``index``/``group``/``icon_svg`` to each taste row so the template can
    lay them out in rows of TASTE_GROUP_SIZE, each with its veil icon."""
    for i, row in enumerate(rows):
        row["index"] = i
        row["group"] = i // TASTE_GROUP_SIZE
        row["icon_svg"] = mark_safe(  # noqa: S308 - fixed, hand-authored icon markup
            _TASTE_ICONS.get(row["question"], _DEFAULT_TASTE_ICON)
        )
    return rows


def _score_faq_url():
    """The /guide anchor for the Cinephilia Score entry."""
    from ops.models import Faq

    return Faq.url_for("Cinephilia Score")


def _demo_badges(limit=14):
    """Collection badges for the homepage's scrolling band, struck with an
    invented member so the plates read as a real member's — nobody's actual
    record is shown here. The art is the stored plate (``Collection.badge_svg``),
    the same one a member earns."""
    from catalog.badge import render as render_badge

    rows = (
        Collection.objects.select_related("lens")
        .exclude(badge_svg="")
        .order_by("?")[:limit]
    )
    return [
        {
            "name": c.name,
            "lens": c.lens.singular,
            # fixed, generated badge markup (no user input reaches it)
            "svg": mark_safe(  # noqa: S308
                render_badge(c, DEMO_BADGE_MEMBER, DEMO_BADGE_PROFILE)
            ),
        }
        for c in rows
    ]


# How many real Watch Guides the homepage's third box cycles through.
DEMO_GUIDES = 6
_GUIDE_LEADS = 3


def _demo_guides(limit=DEMO_GUIDES):
    """Real Watch Guides for the homepage's Film Guides box: canon films only,
    a fresh random handful each load, each with its title, year, director(s),
    its public page and the first three claims of its case for watching —
    the bold lines, with the Wikipedia brackets taken out."""
    from catalog.models import WatchGuide
    from catalog.templatetags.watch_guide import wiki_plain

    rows = (
        WatchGuide.objects.filter(
            film_id__in=get_canon_index()["canon_film_ids"],
            film__orphaned_via_campaign=False,
        )
        .select_related("film")
        .order_by("?")[: limit * 2]
    )
    guides = []
    for guide in rows:
        leads = [wiki_plain(lead) for lead, _ in guide.points("case")][:_GUIDE_LEADS]
        if len(leads) < _GUIDE_LEADS:
            continue
        film = guide.film
        guides.append(
            {
                "title": film.title,
                "year": film.release_date.year if film.release_date else "",
                "director": " & ".join(
                    d.strip() for d in (film.director or "").split(",") if d.strip()
                ),
                "url": reverse("watch_guide_page", args=[film.tmdb_id]),
                "leads": leads,
            }
        )
        if len(guides) == limit:
            break
    return guides


def _canon_cards(limit=24):
    """The /canon cards, ready for the homepage's scrolling shelf: lens, name,
    film count, year span, a few poster thumbnails and the card's own colour.
    Shuffled per request and capped, since this is a decorative band."""
    from collections import defaultdict

    from catalog.models import CollectionFilm
    from catalog.views import CANON_CARD_COLORS, _readable_text

    years, posters = defaultdict(list), defaultdict(list)
    rows = CollectionFilm.objects.filter(film__orphaned_via_campaign=False).values_list(
        "collection_id", "film__release_date__year", "film__poster_path"
    )
    for cid, year, poster in rows:
        if year:
            years[cid].append(year)
        if poster and len(posters[cid]) < 3:
            posters[cid].append(f"https://image.tmdb.org/t/p/w92{poster}")
    sizes = get_canon_index()["coll_size"]

    cards = []
    for c in Collection.objects.select_related("lens").order_by("?")[:limit]:
        yrs = years.get(c.id, [])
        lo, hi = (min(yrs), max(yrs)) if yrs else (None, None)
        first, _, rest = c.name.partition(" ")
        bg = CANON_CARD_COLORS.get(c.lens.slug, "#736e64")
        cards.append(
            {
                "name_first": first,
                "name_rest": rest,
                "slug": c.slug,
                "lens_name": c.lens.singular,
                "films": sizes.get(c.id, 0),
                "span": ""
                if lo is None
                else str(lo)
                if lo == hi
                else f"{lo}\u2013{hi}",
                "posters": posters.get(c.id, []),
                "bg": bg,
                "ink": _readable_text(bg),
            }
        )
    return cards


def _canon_span():
    """The canon's reach, earliest release year to latest, as one label."""
    from catalog.models import CollectionFilm

    rows = CollectionFilm.objects.filter(
        film__orphaned_via_campaign=False, film__release_date__isnull=False
    ).values_list("film__release_date__year", flat=True)
    years = [y for y in rows if y]
    if not years:
        return ""
    lo, hi = min(years), max(years)
    return str(lo) if lo == hi else f"{lo}\u2013{hi}"


def onboarding(request):
    """The wizard shell. One template, five steps, entirely JS-driven.

    Also the PUBLIC front door at ``/`` — a signed-in member hitting the root
    lands on their own page instead (mirroring the old Logger-as-homepage
    behavior); explicit ``/onboarding/`` still serves everyone, since a member
    who never finished the wizard should be able to resume it."""
    user = request.user
    if user.is_authenticated and request.path == "/":
        return redirect("my_profile")
    if user.is_authenticated:
        taste_rows = _annotate_taste_groups(_taste_rows(user))
        top_ten_slots = []
        for i, tid in enumerate(_fav_slots(user), start=1):
            b = movie_basics(tid) if tid else None
            top_ten_slots.append(
                {
                    "rank": i,
                    "tmdb_id": tid or "",
                    "label": (
                        f"{b['title']} ({b['year']})"
                        if b and b.get("year")
                        else (b["title"] if b else "")
                    ),
                    "poster_url": b.get("poster_url", "") if b else "",
                }
            )
        profile_prefill = {
            "bio": user.bio,
            "avatar": user.avatar,
            "birth_year": user.birth_year or "",
            "country": user.country.code if user.country else "",
            "region": user.region,
            "twitter": user.twitter_handle,
            "letterboxd": user.letterboxd_username,
            "website": user.website_url,
        }
    else:
        taste_rows = _annotate_taste_groups(
            [
                {
                    "id": q.id,
                    "question": q.question,
                    "type": q.type,
                    "label": "",
                    "tmdb_id": "",
                    "answered": False,
                }
                for q in TasteQuestion.objects.filter(is_active=True).order_by("id")[
                    : TASTE_ROW * 2
                ]
            ]
        )
        top_ten_slots = [
            {"rank": i, "tmdb_id": "", "label": "", "poster_url": ""}
            for i in range(1, TOP_TEN + 1)
        ]
        profile_prefill = {
            "bio": "",
            "avatar": "",
            "birth_year": "",
            "country": "",
            "region": "",
            "twitter": "",
            "letterboxd": "",
            "website": "",
        }

    taste_groups = [
        taste_rows[i : i + TASTE_GROUP_SIZE]
        for i in range(0, len(taste_rows), TASTE_GROUP_SIZE)
    ]
    labels, default_idx = decade_labels()
    canon_stats = catalog_stats()
    return render(
        request,
        "onboarding.html",
        {
            "taste_groups": taste_groups,
            "taste_row_size": TASTE_ROW,
            "top_ten_slots": top_ten_slots,
            "top_ten_size": TOP_TEN,
            "profile_prefill": profile_prefill,
            "avatar_options": [
                {"slug": s, "label": lbl} for s, lbl, _svg in avatars.AVATARS
            ],
            "bio_max": user._meta.get_field("bio").max_length
            if user.is_authenticated
            else 240,
            "countries": list(countries),
            "birth_year_min": MIN_BIRTH_YEAR,
            "birth_year_max": timezone.now().year - MIN_AGE,
            "foreign_choices": FOREIGN_CHOICES,
            "collection_types": COLLECTION_TYPES,
            "decade_labels": labels,
            "decade_default_idx": default_idx,
            "decade_default_label": labels[default_idx] if labels else "1930s",
            "decade_max_idx": max(len(labels) - 1, 0),
            # This wizard IS the post-signup welcome experience — the generic
            # "Welcome! Things to do" toast (partials/_onboarding.html) would
            # otherwise pop up over it the moment a fresh signup lands here.
            "hide_welcome_toast": True,
            "seo": page_seo(request, "home"),
            # The homepage's hero mosaic + canon "shelf" (see templates/onboarding.html)
            # — only ever shown when this view is serving "/", but harmless to always
            # compute (cheap, cached). Fresh random samples each load, so both look
            # a little different every visit. The mosaic shows film TITLES ONLY, no
            # poster art — TMDB imagery is barred on marketing surfaces by its
            # license (see catalog.views.pitch_modal_context for the same rule).
            # The canon's size has ONE definition, catalog_stats(); the
            # templates add the thousands separator (|commas).
            "canon_film_count": canon_stats["film_count"],
            "canon_collection_count": canon_stats["collection_count"],
            "canon_cards": _canon_cards(),
            "canon_span": _canon_span(),
            "demo_badges": _demo_badges(),
            "demo_guides": _demo_guides(),
            "canon_max_points": fmt_points(get_canon_index()["max_score"]),
            # the ceiling the Letterboxd step teases before any upload happens
            "canon_max_score": fmt_points(get_canon_index()["max_score"]),
            "score_faq_url": _score_faq_url(),
            "shelf_collections": list(
                Collection.objects.order_by("?").values_list("name", flat=True)[:18]
            ),
            "mosaic_titles": list(
                Film.objects.filter(
                    orphaned_via_campaign=False, memberships__isnull=False
                )
                .distinct()
                .order_by("?")
                .values_list("title", flat=True)[:30]
            ),
        },
    )


@require_GET
def onboarding_movie_search(request):
    """Public TMDB movie lookup for the wizard's Taste (film questions) and Top
    Ten steps — safe to expose logged-out because both are TMDB-id-only picks,
    hydrated live at display time (nothing about the film itself is trusted
    from the client). Mirrors accounts.views.favorites_search, minus the
    per-user "already picked" flag (the client already knows its own picks)."""
    q = (request.GET.get("q") or "").strip()
    if len(q) < _SEARCH_MIN_QUERY:
        return _json_results([])
    try:
        raw = search_movie(q)
    except Exception:
        return _json_results([])
    results = []
    for m in raw[:12]:
        tid = m.get("id")
        if not tid:
            continue
        poster = m.get("poster_path")
        results.append(
            {
                "tmdb_id": tid,
                "title": m.get("title") or m.get("original_title") or "",
                "year": (m.get("release_date") or "")[:4],
                "poster_url": (
                    f"https://image.tmdb.org/t/p/w92{poster}" if poster else ""
                ),
            }
        )
    return _json_results(results)


@require_GET
def onboarding_person_search(request):
    """Public TMDB person lookup for the wizard's Taste director questions.
    Mirrors accounts.views.person_search, public instead of login-gated."""
    q = (request.GET.get("q") or "").strip()
    if len(q) < _SEARCH_MIN_QUERY:
        return _json_results([])
    try:
        raw = search_person(q)
    except Exception:
        return _json_results([])
    results = []
    for p in raw[:8]:
        pid = p.get("id")
        if not pid:
            continue
        known = [k.get("title") or k.get("name") for k in (p.get("known_for") or [])]
        known = [k for k in known if k][:2]
        profile_path = p.get("profile_path")
        results.append(
            {
                "tmdb_id": pid,
                "name": p.get("name") or "",
                "known_for": ", ".join(known),
                "poster_url": (
                    f"https://image.tmdb.org/t/p/w92{profile_path}"
                    if profile_path
                    else ""
                ),
            }
        )
    return _json_results(results)


@require_GET
def onboarding_pick_meta(request):
    """Public: the metadata shown once a Taste answer is picked. For a film,
    ``{year, director, in_canon}``; for a director, their filmography as one
    comma-joined ``films`` string. Never 500s on a bad/unresolvable id — the
    client just shows nothing rather than an error."""
    tmdb_id = _int_or_none(request.GET.get("tmdb_id"))
    if tmdb_id is None:
        return JsonResponse({"ok": False}, status=400)

    if request.GET.get("type") == "director":
        return JsonResponse({"ok": True, "films": _director_film_titles(tmdb_id)})

    basics = movie_basics(tmdb_id)
    if not basics:
        return JsonResponse({"ok": False}, status=404)

    from catalog.models import Film
    from scoring.scoring import get_canon_index

    film = Film.objects.filter(tmdb_id=tmdb_id).first()
    in_canon = bool(film and film.id in get_canon_index()["canon_film_ids"])
    return JsonResponse(
        {
            "ok": True,
            "year": basics.get("year") or "",
            "director": basics.get("director") or "",
            "in_canon": in_canon,
        }
    )


_STASH_PER_IP_PER_HOUR = 10


@require_POST
def onboarding_letterboxd_discard(request):
    """Public: drop a parked export (the guest hit Reset on the Letterboxd step).
    Deletes the stashed payload so it can never be claimed at sign-up. Takes the
    opaque token the browser holds; unknown or already-claimed tokens are a
    no-op, and the response is always OK so a stale token can't wedge the UI."""
    from accounts.letterboxd import discard_pending

    try:
        data = json.loads(request.body.decode() or "{}")
    except (ValueError, UnicodeDecodeError):
        data = {}
    discarded = discard_pending(str(data.get("token", "")))
    return JsonResponse({"ok": True, "discarded": discarded})


@require_POST
def onboarding_letterboxd_stash(request):
    """Public: a guest's Letterboxd export, parsed and parked as a
    ``PendingLetterboxdImport`` until they have an account (see that model).
    Same size cap as the ``/settings`` upload, plus a per-IP hourly cap as the
    abuse backstop — this is an unauthenticated upload endpoint. Returns the
    row's opaque ``token`` (the browser keeps it in the wizard's state) and the
    counts, so the wizard can say what's waiting. Never 500s on a bad zip."""
    from accounts.letterboxd import (
        LetterboxdImportError,
        normalize_rating_map,
        projected_score,
        stash_pending,
    )
    from accounts.magiclink import _client_ip
    from accounts.views import MAX_LETTERBOXD_UPLOAD_BYTES

    ip_key = f"lb_stash_ip_{_client_ip(request)}"
    if (cache.get(ip_key) or 0) >= _STASH_PER_IP_PER_HOUR:
        return JsonResponse(
            {
                "ok": False,
                "error": "Too many uploads from this connection — try again later.",
            },
            status=429,
        )

    upload = request.FILES.get("file")
    if not upload:
        return JsonResponse({"ok": False, "error": "No file was uploaded."}, status=400)
    if upload.size > MAX_LETTERBOXD_UPLOAD_BYTES:
        return JsonResponse(
            {"ok": False, "error": "That file is too large."}, status=400
        )

    try:
        row = stash_pending(
            upload.read(), normalize_rating_map(request.POST.get("rating_map"))
        )
    except LetterboxdImportError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)
    # A username connected first on /letterboxd/ travels with the export, so
    # one token claims both at sign-up.
    from accounts.letterboxd import carry_username

    carry_username(row, request.POST.get("token"))

    # a cache hiccup must not fail a good upload
    with contextlib.suppress(Exception):
        cache.set(ip_key, (cache.get(ip_key) or 0) + 1, 60 * 60)
    # Where this history stands against the canon, computed from the stashed
    # JSON right now — the payoff of importing, shown before the account exists.
    standing = projected_score(row.payload)
    return JsonResponse(
        {
            "ok": True,
            "token": row.token,
            "films": row.film_count,
            "lists": row.list_count,
            "canon_films": standing["matched"],
            "score": standing["score"],
            "pct": f"{standing['pct']}%",
            "standing": standing,
        }
    )


def _director_film_titles(person_id, limit=3):
    """Comma-joined titles of a TMDB person's directed films, by popularity —
    mirrors accounts.views._director_collage (same TMDB call), cached a day."""
    key = f"onboard_dir_films_{person_id}_{limit}"
    hit = cache.get(key)
    if hit is not None:
        return hit

    from catalog import tmdb as tmdb_module

    titles = []
    try:
        d = tmdb_module._get(f"/person/{person_id}", append_to_response="movie_credits")
    except Exception:
        d = None
    if d:
        crew = (d.get("movie_credits") or {}).get("crew") or []
        directed = [c for c in crew if c.get("job") == "Director" and c.get("title")]
        seen = set()
        for c in sorted(directed, key=lambda x: x.get("popularity", 0), reverse=True):
            t = c["title"]
            if t in seen:
                continue
            seen.add(t)
            titles.append(t)
            if len(titles) >= limit:
                break
    result = ", ".join(titles)
    cache.set(key, result, 60 * 60 * 24)
    return result


def _json_results(results):
    return JsonResponse({"results": results})


def _int_or_none(x):
    try:
        return int(x)
    except (TypeError, ValueError):
        return None


def _safe_resolve(resolve_film, tmdb_id):
    """``resolve_film(tmdb_id)``, swallowing a TMDB/network failure on a single
    pick rather than failing the whole pairing request over one bad film."""
    import logging

    try:
        return resolve_film(tmdb_id)
    except Exception:
        logging.getLogger(__name__).warning(
            "onboarding pairing: could not resolve tmdb id %s", tmdb_id
        )
        return None


@require_POST
def onboarding_pair(request):
    """Public: given the wizard's Top Ten (TMDB ids) + the 3-question survey,
    resolve each film to a local ``Film`` row (creating it via TMDB sync if it's
    new — the same path Tracks/campaigns use, ``tracks.services.resolve_film``)
    and run the one-shot AI pairing (``ai.pairing.pair_collections_rich``),
    returning up to 3 recommended Collections. Guardrails: a minimum film count
    and a session-scoped throttle (below).

    If the visitor is already signed in and reached this step after importing
    their Letterboxd data (step 4), that full watch history is folded in as
    ``seen_film_ids`` — otherwise a Collection they've basically already
    finished could still get recommended, since the Top Ten alone is only
    ever 10 films."""
    from ai.pairing import PairingError, pair_collections_rich
    from tracks.services import resolve_film

    try:
        data = json.loads(request.body.decode() or "{}")
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "bad_request"}, status=400)
    topten = data.get("topten") if isinstance(data.get("topten"), list) else []
    answers = data.get("answers") if isinstance(data.get("answers"), dict) else {}
    tmdb_ids = [i for i in (_int_or_none(x) for x in topten) if i is not None]
    if len(tmdb_ids) < 10:
        return JsonResponse({"ok": False, "error": "need_more", "min": 10}, status=400)

    now = time.time()
    hist = [
        t
        for t in request.session.get("onboard_pair_calls", [])
        if now - t < _PAIR_WINDOW_SECS
    ]
    if len(hist) >= _PAIR_MAX_PER_WINDOW:
        return JsonResponse({"ok": False, "error": "throttled"}, status=429)
    hist.append(now)
    request.session["onboard_pair_calls"] = hist

    films = [
        f for f in (_safe_resolve(resolve_film, tid) for tid in tmdb_ids[:TOP_TEN]) if f
    ]
    if len(films) < 10:
        return JsonResponse({"ok": False, "error": "need_more", "min": 10}, status=400)
    ratings = {str(f.id): 1.0 for f in films}

    seen_film_ids = {f.id for f in films}
    if request.user.is_authenticated:
        from accounts.models import UserFilm

        seen_film_ids |= set(
            UserFilm.objects.filter(user=request.user).values_list("film_id", flat=True)
        )

    try:
        result = pair_collections_rich(
            ratings, answers, limit=3, seen_film_ids=seen_film_ids
        )
    except PairingError:
        return JsonResponse({"ok": False, "error": "pairing_failed"}, status=503)
    picks = [
        {
            "id": p["id"],
            "name": p["name"],
            "lens": p["lens"],
            "reason": p.get("reason", ""),
            "points": p.get("points"),
        }
        for p in (result.get("picks") or [])
    ]
    return JsonResponse({"ok": True, "picks": picks})
