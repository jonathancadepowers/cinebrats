"""Member-facing campaign endpoints (on a collection's drill-in panel):
TMDB search for add/replace, campaign creation (with the limits + duplicate-target
guard), and voting. All JSON/AJAX; CSRF-protected via the session middleware.
"""

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape, format_html
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_GET, require_POST

from catalog.models import Collection, CollectionFilm
from catalog.tmdb import search_movie

from .models import (
    ACTIVE_STATUS_VALUES,
    Campaign,
    CampaignReason,
    CampaignType,
    CampaignVote,
)
from .services import open_voting
from .validation import start_validation_async

MAX_ACTIVE_PER_COLLECTION_DEFAULT = 3
MAX_ACTIVE_PER_USER_DEFAULT = 1


def _setting_int(key, default):
    from ops.models import Setting

    try:
        return int(Setting.get(key, default) or default)
    except (ValueError, TypeError):
        return default


def _max_active_per_collection():
    """The cap on simultaneously-active campaigns per collection — an editable
    ``ops.Setting`` (``campaign_max_active_per_collection``), not a hardcoded value."""
    return _setting_int(
        "campaign_max_active_per_collection", MAX_ACTIVE_PER_COLLECTION_DEFAULT
    )


def _max_active_per_user():
    """The cap on simultaneously-active campaigns one user may have across ALL
    collections — an editable ``ops.Setting`` (``campaign_max_active_per_user``),
    not a hardcoded value."""
    return _setting_int("campaign_max_active_per_user", MAX_ACTIVE_PER_USER_DEFAULT)


def _justification_clause(campaign):
    """Fold a campaign's selected reason labels into one flowing clause that
    reads after "<Name> believes that …", joined with an Oxford-comma list.

    Reason labels lead with a generic subject ("The film …", "The new film …").
    The first clause names the actual film; any later clause about the same film
    uses "it" so the title isn't repeated. Labels with no such subject just get
    their first letter lowered to flow."""
    if campaign.type == CampaignType.REMOVE:
        film_name = campaign.remove_film.title if campaign.remove_film_id else ""
        film_url = campaign.remove_film.tmdb_url if campaign.remove_film_id else ""
    else:  # ADD / REPLACE — the proposed film
        film_name = campaign.new_film_title
        film_url = (
            f"https://www.themoviedb.org/movie/{campaign.new_film_tmdb_id}"
            if campaign.new_film_tmdb_id
            else ""
        )
    film_link = (
        format_html(
            '<a class="camp__film-link" href="{}" target="_blank" rel="noopener">{}</a>',
            film_url,
            film_name,
        )
        if film_name and film_url
        else escape(film_name)
    )

    parts = []
    for reason in campaign.reasons.all():
        text = reason.label.strip().rstrip(".")
        if not text:
            continue
        first = not parts
        for prefix in ("The film", "The new film"):
            if text.startswith(prefix):
                rest = text[len(prefix) :]
                # First mention names the film (as a link); later ones use "it".
                part = (
                    format_html("{}{}", film_link, rest)
                    if (first and film_name)
                    else escape("it" + rest)
                )
                break
        else:
            part = escape(text[0].lower() + text[1:])
        parts.append(part)

    if not parts:
        return ""
    if len(parts) == 1:
        body = parts[0]
    elif len(parts) == 2:
        body = f"{parts[0]} and {parts[1]}"
    else:
        body = ", ".join(parts[:-1]) + ", and " + parts[-1]
    return mark_safe(body)  # noqa: S308 — all interpolated pieces are escaped above


# --------------------------------------------------------------- panel ----------


def campaign_directory_rows():
    """Site-wide list of active (VOTING / PASSED) campaigns for the Community
    "Campaigns" directory — one row per campaign with the collection + Lens it
    belongs to, its proposed change, vote tally, and voting deadline. Ordered by
    soonest deadline first; the client can re-sort by Lens type."""
    active = list(
        Campaign.objects.filter(
            status__in=[Campaign.Status.VOTING, Campaign.Status.PASSED],
        )
        .select_related("collection", "collection__lens", "proposer", "remove_film")
        .annotate(nvotes=Count("votes"))
        .order_by("voting_deadline")
    )
    now = timezone.now()
    return [
        {
            "id": c.id,
            "type": c.type,
            "implementing": c.status == Campaign.Status.PASSED,
            "collection_name": c.collection.name,
            "collection_slug": c.collection.slug,
            "lens_name": c.collection.lens.name,
            "lens_slug": c.collection.lens.slug,
            "film_out": c.remove_film.title if c.remove_film_id else "",
            "film_in": c.new_film_title,
            "poster_out": c.remove_film.poster_url if c.remove_film_id else "",
            "poster_in": (
                f"https://image.tmdb.org/t/p/w92{c.new_film_poster_path}"
                if c.new_film_poster_path
                else ""
            ),
            "proposer": c.proposer.get_full_name() or c.proposer.profile_slug,
            "nvotes": c.nvotes,
            "votes_required": c.votes_required,
            "deadline": c.voting_deadline,
            "days_remain": (
                max(0, (c.voting_deadline - now).days) if c.voting_deadline else 0
            ),
        }
        for c in active
    ]


def campaign_panel_context(collection, user):
    """Everything a collection's Campaigns section needs: the active (voting)
    campaigns with vote state for this viewer, plus whether they may start one."""
    # Shown on the panel: campaigns still gathering votes (VOTING) AND ones that
    # just crossed the threshold and are being applied to the canon (PASSED — the
    # "being implemented" state). A PASSED campaign stays visible until enactment
    # finishes and flips it to ENACTED (terminal), at which point it drops out here
    # and the client animates it away.
    active = list(
        Campaign.objects.filter(
            collection=collection,
            status__in=[Campaign.Status.VOTING, Campaign.Status.PASSED],
        )
        .select_related("proposer", "remove_film")
        .annotate(nvotes=Count("votes"))
        .order_by("voting_deadline")
    )
    my_votes = set()
    if user.is_authenticated:
        my_votes = set(
            CampaignVote.objects.filter(campaign__in=active, user=user).values_list(
                "campaign_id", flat=True
            )
        )
    now = timezone.now()
    # Chronological number (1..3) per active campaign — oldest is #1. Recomputed
    # each render, so a closed campaign auto-renumbers the survivors.
    chrono = {
        c.id: i for i, c in enumerate(sorted(active, key=lambda c: c.created_at), 1)
    }
    rows = [
        {
            "c": c,
            "num": chrono[c.id],
            "implementing": c.status == Campaign.Status.PASSED,
            "voted": c.id in my_votes,
            "is_mine": user.is_authenticated and c.proposer_id == user.id,
            "days_remain": (
                max(0, (c.voting_deadline - now).days) if c.voting_deadline else 0
            ),
            "voters": list(c.votes.select_related("user").order_by("created_at")),
            "justification": _justification_clause(c),
        }
        for c in active
    ]

    # May this viewer start a campaign here?
    can_create, why = False, ""
    if user.is_authenticated:
        if (
            Campaign.objects.filter(
                proposer=user, status__in=ACTIVE_STATUS_VALUES
            ).count()
            >= _max_active_per_user()
        ):
            why = "You've reached your maximum number of active campaigns."
        elif (
            Campaign.objects.filter(
                collection=collection, status__in=ACTIVE_STATUS_VALUES
            ).count()
            >= _max_active_per_collection()
        ):
            why = "This Collection already has its maximum number of campaigns."
        else:
            can_create = True

    reasons = {
        t: list(CampaignReason.objects.filter(campaign_type=t, is_active=True))
        for t in (CampaignType.ADD, CampaignType.REMOVE, CampaignType.REPLACE)
    }
    members = list(
        CollectionFilm.objects.filter(collection=collection)
        .select_related("film")
        .order_by("film__title")
    )
    past = list(
        Campaign.objects.filter(collection=collection)
        .exclude(status__in=list(ACTIVE_STATUS_VALUES))
        .select_related("remove_film")
        .order_by("-updated_at")[:30]
    )
    from ops.models import Setting

    try:
        default_votes_required = int(Setting.get("campaign_votes_required", "10") or 10)
    except ValueError:
        default_votes_required = 10
    try:
        default_voting_window_days = int(
            Setting.get("campaign_voting_window_days", "90") or 90
        )
    except ValueError:
        default_voting_window_days = 90
    # A cheap signature of the panel's live state. The page polls the panel and
    # only re-renders when this changes — so a newly-validated / enacted / expired
    # campaign appears or disappears on its own, with no constant re-rendering.
    # Two parts:
    #   • active — status so a VOTING→PASSED ("implementing") flip and a
    #     PASSED→gone (enacted) transition both trigger a client refresh;
    #   • past — id:status of every terminal campaign, so one going terminal
    #     (incl. VALIDATING→rejected, which never appears in the active set) also
    #     changes the signature and refreshes the "Past campaigns" list in place.
    active_sig = ",".join(f"{r['c'].id}:{r['c'].status}:{r['c'].nvotes}" for r in rows)
    past_sig = ",".join(f"{p.id}:{p.status}" for p in past)
    campaign_sig = f"{active_sig}|{past_sig}"
    return {
        "collection": collection,
        "campaign_rows": rows,
        "campaign_sig": campaign_sig,
        "can_create": can_create,
        "cannot_create_reason": why,
        "campaign_reasons": reasons,
        "collection_members": members,
        "has_past_campaigns": bool(past),
        "past_campaigns": past,
        "default_votes_required": default_votes_required,
        "default_voting_window_days": default_voting_window_days,
    }


def _render_panel(request, collection):
    ctx = campaign_panel_context(collection, request.user)
    ctx["request"] = request
    return render_to_string("partials/_campaigns_panel.html", ctx, request=request)


# --------------------------------------------------------------- search ---------


def _new_film_problem(collection, tmdb_id, title, year):
    """Why this film cannot be proposed for ``collection`` — it is already
    there, or it is a short (the canon holds features only) — or "" when it
    can. The running time is asked of TMDB, since the film may not be one we
    hold yet; if TMDB cannot say, the film is not held back for that."""
    if _collection_has_film(collection, tmdb_id, title, year):
        return "That film is already in this collection."
    from catalog import tmdb
    from catalog.models import FEATURE_MINUTES

    minutes = tmdb.movie_runtime(tmdb_id)
    if minutes and minutes < FEATURE_MINUTES:
        return f"That film runs {minutes} minutes. The canon holds feature films only."
    return ""


def _collection_has_film(collection, tmdb_id=None, title=None, year=None):
    """Is a film already a member of ``collection``? Matches on TMDB id (the real
    identity) AND, as a safety net, on exact title + release year. The title/year
    fallback catches films whose stored ``tmdb_id`` differs from the one a fresh
    TMDB search returns (e.g. legacy/placeholder ids), so a member film can never
    be proposed for adding again."""
    members = CollectionFilm.objects.filter(collection=collection)
    if tmdb_id and members.filter(film__tmdb_id=tmdb_id).exists():
        return True
    if title and year:
        try:
            yr = int(year)
        except (TypeError, ValueError):
            yr = None
        if (
            yr
            and members.filter(
                film__title__iexact=title.strip(), film__release_date__year=yr
            ).exists()
        ):
            return True
    return False


@require_GET
def campaign_panel(request):
    """Re-render the collection page's campaigns panel (for the auto-refresh poll)."""
    collection = get_object_or_404(Collection, slug=request.GET.get("collection"))
    return JsonResponse({"panel": _render_panel(request, collection)})


@require_GET
def campaign_search(request):
    """TMDB movie search for the add/replace film picker. When a ``collection``
    slug is supplied, each result is flagged ``in_collection`` so the modal can
    block picking a film that's already a member (right at selection time)."""
    q = (request.GET.get("q") or "").strip()
    if len(q) < 2:
        return JsonResponse({"results": []})
    collection = Collection.objects.filter(slug=request.GET.get("collection")).first()
    try:
        raw = search_movie(q)
    except Exception:
        return JsonResponse({"results": []})
    results = []
    for m in raw[:12]:
        tid = m.get("id")
        if not tid:
            continue
        poster = m.get("poster_path")
        title = m.get("title") or m.get("original_title") or ""
        year = (m.get("release_date") or "")[:4]
        results.append(
            {
                "tmdb_id": tid,
                "title": title,
                "year": year,
                "overview": m.get("overview") or "",
                "poster_path": poster or "",
                "poster_url": (
                    f"https://image.tmdb.org/t/p/w92{poster}" if poster else ""
                ),
                "in_collection": bool(
                    collection and _collection_has_film(collection, tid, title, year)
                ),
            }
        )
    return JsonResponse({"results": results})


# --------------------------------------------------------------- create ---------


def _err(msg, code=400):
    return JsonResponse({"ok": False, "error": msg}, status=code)


@require_POST
def campaign_create(request):
    if not request.user.is_authenticated:
        return _err("Sign in to start a campaign.", 403)
    user = request.user
    ctype = request.POST.get("type")
    if ctype not in CampaignType.values:
        return _err("Pick a campaign type.")

    collection = get_object_or_404(Collection, slug=request.POST.get("collection"))
    reason_ids = request.POST.getlist("reasons")
    reasons = list(
        CampaignReason.objects.filter(
            id__in=reason_ids, campaign_type=ctype, is_active=True
        )
    )
    if not reasons:
        return _err("Choose at least one reason.")

    remove_film = None
    if ctype in (CampaignType.REMOVE, CampaignType.REPLACE):
        remove_film = get_object_or_404(
            CollectionFilm,
            collection=collection,
            film_id=request.POST.get("remove_film"),
        ).film
    new_fields = {}
    if ctype in (CampaignType.ADD, CampaignType.REPLACE):
        try:
            tmdb_id = int(request.POST.get("new_film_tmdb_id") or "")
        except ValueError:
            return _err("Pick a film to add.")
        new_title = (request.POST.get("new_film_title") or "")[:255]
        new_year = int(request.POST.get("new_film_year") or 0) or None
        problem = _new_film_problem(collection, tmdb_id, new_title, new_year)
        if problem:
            return _err(problem)
        from catalog.tmdb import movie_directors

        new_fields = {
            "new_film_tmdb_id": tmdb_id,
            "new_film_title": new_title,
            "new_film_year": new_year,
            "new_film_director": movie_directors(tmdb_id)[:255],
            "new_film_poster_path": (request.POST.get("new_film_poster_path") or "")[
                :255
            ],
            "new_film_overview": request.POST.get("new_film_overview") or "",
        }

    try:
        with transaction.atomic():
            # Row-lock the user then the collection so both caps (per-user across
            # all collections, per-collection) are race-safe — a partial-unique
            # constraint can't express a configurable N, so enforcement is here.
            get_user_model().objects.select_for_update().get(pk=user.pk)
            locked = Collection.objects.select_for_update().get(pk=collection.pk)
            if (
                Campaign.objects.filter(
                    proposer=user, status__in=ACTIVE_STATUS_VALUES
                ).count()
                >= _max_active_per_user()
            ):
                return _err("You've reached your maximum number of active campaigns.")
            if (
                Campaign.objects.filter(
                    collection=locked, status__in=ACTIVE_STATUS_VALUES
                ).count()
                >= _max_active_per_collection()
            ):
                return _err(
                    "This Collection already has its maximum number of campaigns."
                )

            campaign = Campaign.objects.create(
                collection=locked,
                proposer=user,
                type=ctype,
                status=Campaign.Status.VALIDATING,
                remove_film=remove_film,
                **new_fields,
            )
            campaign.reasons.set(reasons)
            if ctype == CampaignType.REMOVE:
                open_voting(campaign)  # no AI check needed
    except IntegrityError:
        # A partial-unique constraint fired (duplicate target, or 1-per-user race).
        return _err("There's already an active campaign for that film.")

    from . import tracking

    tracking.on_created(campaign)  # feed: "You started a campaign…"
    if ctype in (CampaignType.ADD, CampaignType.REPLACE):
        start_validation_async(campaign)
        msg = "Campaign submitted — we're validating it. You'll be notified."
    else:
        msg = "Campaign is open for voting."
    return JsonResponse(
        {"ok": True, "message": msg, "panel": _render_panel(request, collection)}
    )


# --------------------------------------------------------------- vote -----------


def _load_voting_campaign(pk):
    return Campaign.objects.filter(pk=pk, status=Campaign.Status.VOTING).first()


@require_POST
def campaign_vote(request):
    if not request.user.is_authenticated:
        return _err("Sign in to vote.", 403)
    campaign = _load_voting_campaign(request.POST.get("campaign"))
    if campaign is None:
        return _err("This campaign isn't open for voting.")
    if campaign.proposer_id == request.user.id:
        return _err("You can't vote on your own campaign.")

    crossed = False
    with transaction.atomic():
        locked = Campaign.objects.select_for_update().get(pk=campaign.pk)
        if locked.status != Campaign.Status.VOTING:
            return _err("This campaign isn't open for voting.")
        CampaignVote.objects.get_or_create(campaign=locked, user=request.user)
        if locked.votes_required and locked.votes.count() >= locked.votes_required:
            locked.status = Campaign.Status.PASSED
            locked.save(update_fields=["status", "updated_at"])
            crossed = True

    from . import tracking

    tracking.on_voted(campaign, request.user.id)  # feed: "You voted for…"
    if crossed:  # enact off the request, once this txn commits
        from .services import enact_campaign_async

        enact_campaign_async(campaign)
    # `ratified` tells the voter's page this was the deciding vote → fire the
    # subtle celebration; the panel already shows the campaign as "implementing".
    return JsonResponse(
        {
            "ok": True,
            "ratified": crossed,
            "panel": _render_panel(request, campaign.collection),
        }
    )


@require_POST
def campaign_unvote(request):
    if not request.user.is_authenticated:
        return _err("Sign in first.", 403)
    campaign = _load_voting_campaign(request.POST.get("campaign"))
    if campaign is None:
        return _err("Voting has closed on this campaign.")
    CampaignVote.objects.filter(campaign=campaign, user=request.user).delete()
    from . import tracking

    tracking.on_unvoted(campaign, request.user.id)  # drop the "You voted…" event
    return JsonResponse(
        {"ok": True, "panel": _render_panel(request, campaign.collection)}
    )


# ---------------------------------------------------- notifications (Phase 7) ----


@require_GET
def campaign_notifications(request):
    """Unacknowledged sticky-toast notifications for the current user."""
    if not request.user.is_authenticated:
        return JsonResponse({"notifications": []})
    from .models import CampaignNotification

    items = (
        CampaignNotification.objects.filter(
            user=request.user, acknowledged_at__isnull=True
        )
        .select_related("campaign", "campaign__collection")
        .order_by("created_at")
    )
    out = []
    for n in items:
        c = n.campaign
        prefix, suffix, tone = _NOTIFICATION_PARTS.get(
            n.kind, ("Campaign update for ", ".", "ok")
        )
        # A rejected campaign points the proposer to their Settings, where the
        # reason will live once that page is built. Only the word "Settings" links.
        cta_prefix, cta_text, cta_url = "", "", ""
        if n.kind == "validation_rejected":
            cta_prefix = "See the reason in "
            cta_text = "Settings"
            cta_url = reverse("account_settings")
        out.append(
            {
                "id": n.id,
                "kind": n.kind,
                "tone": tone,  # ok | error → the standard toast dot color
                "collection": c.collection.name,  # the only linked part of the body
                "slug": c.collection.slug,
                "prefix": prefix,
                "suffix": suffix,
                "cta_prefix": cta_prefix,  # plain text before the linked word
                "cta_text": cta_text,  # the linked call-to-action word
                "cta_url": cta_url,
            }
        )
    return JsonResponse({"notifications": out})


# (prefix, suffix, tone) around the linked collection name, per notification kind.
_NOTIFICATION_PARTS = {
    "validation_accepted": (
        "Your campaign for ",
        " passed validation and is now open for voting.",
        "ok",
    ),
    "validation_rejected": (
        "Your campaign for ",
        " was declined in validation.",
        "error",
    ),
    "approved": (
        "A campaign you backed for ",
        " was approved — the collection was updated.",
        "ok",
    ),
    "expired": (
        "Your campaign for ",
        " expired without enough votes.",
        "error",
    ),
}


@require_POST
def campaign_notification_ack(request, pk):
    if not request.user.is_authenticated:
        return _err("Sign in first.", 403)
    from .models import CampaignNotification

    CampaignNotification.objects.filter(pk=pk, user=request.user).update(
        acknowledged_at=timezone.now()
    )
    return JsonResponse({"ok": True})
