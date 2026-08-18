"""Staff-only admin console (separate from Django's built-in admin and from the
public site). Bootstrap UI, sidebar layout."""

from datetime import timedelta
from functools import wraps
from io import StringIO
from itertools import groupby

from allauth.socialaccount.models import SocialAccount
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.management import call_command, get_commands, load_command_class
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import ProfileQuestion, TasteQuestion
from ai.lenses import LENSES
from ai.models import LLM, AuteurArticle, AuteurSource, Orchestration, Prompt
from campaigns.models import Campaign, CampaignReason, CampaignType
from campaigns.services import EnactmentError, enact
from catalog import tmdb
from catalog.models import Collection, CollectionFilm, Film, HeroImage, Lens
from editorial.models import (
    RETIRED_LENS_SLUGS,
    Nomination,
    Poll,
)
from ops.models import Faq, InfraNotification, Log, Setting
from scoring.models import ScoringWeightsVersion
from scoring.scoring import catalog_stats, example_values

User = get_user_model()


# Console access is limited to staff accounts. Anonymous users are sent to the
# homepage (sign-in); a signed-in non-staff user is redirected to their /canon
# with no error (per the access rules).
def staff_required(view):
    @wraps(view)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect("/")
        if not (request.user.is_active and request.user.is_staff):
            return redirect("canon")
        return view(request, *args, **kwargs)

    return _wrapped


@staff_required
def dashboard(request):
    current_poll = Poll.current()
    counts = {
        "users": User.objects.count(),
        "lenses": Lens.objects.count(),
        "collections": Collection.objects.count(),
        "films": Film.objects.count(),
        # Nominations on the live ballot (the current open poll), 0 if none open.
        "open_nominations": current_poll.nominations.count() if current_poll else 0,
    }
    return render(request, "siteadmin/dashboard.html", {"counts": counts})


@staff_required
def links_list(request):
    """A curated set of links out to related external tools. The Umami analytics
    link is built from UMAMI_WEBSITE_ID so it always points at the current site."""
    links = []
    if settings.UMAMI_WEBSITE_ID:
        links.append(
            {
                "name": "Umami Analytics",
                "desc": "Traffic, referrers, funnels, and event dashboards for CineBrats.",
                "url": f"https://cloud.umami.is/analytics/us/websites/{settings.UMAMI_WEBSITE_ID}",
                "icon": "bi-graph-up-arrow",
            }
        )
    return render(request, "siteadmin/links.html", {"links": links})


# --------------------------------------------------------------- Cookies -------

# Per-device analytics opt-out cookie. When present on a browser, templates/
# partials/_analytics.html does NOT emit the Umami tracker (see that file — keep
# the literal name there in sync with this constant). A first-party, server-set
# cookie: durable under iOS ITP (unlike JS localStorage), and honored whether the
# device is logged in or browsing anonymously. ~10 years so it effectively sticks.
NOTRACK_COOKIE = "cb_notrack"
NOTRACK_MAX_AGE = 10 * 365 * 24 * 60 * 60


@staff_required
def cookies_page(request):
    """Per-device tracking control. Analytics exclusion lives in a browser cookie,
    so this reflects (and toggles) only the CURRENT device — visit this page on
    each device you want to exclude and click the button there."""
    excluded = bool(request.COOKIES.get(NOTRACK_COOKIE))
    return render(request, "siteadmin/cookies.html", {"excluded": excluded})


@staff_required
@require_POST
def cookies_exclude(request):
    """Stop this device from appearing in analytics (set the opt-out cookie)."""
    resp = redirect("siteadmin:cookies")
    resp.set_cookie(
        NOTRACK_COOKIE,
        "1",
        max_age=NOTRACK_MAX_AGE,
        secure=not settings.DEBUG,  # https-only in prod; dev is http
        httponly=True,  # server reads it; JS never needs it
        samesite="Lax",
        path="/",
    )
    messages.success(
        request, "This device is now excluded from analytics. Umami won't track it."
    )
    return resp


@staff_required
@require_POST
def cookies_enable(request):
    """Re-enable analytics on this device (clear the opt-out cookie)."""
    resp = redirect("siteadmin:cookies")
    resp.delete_cookie(NOTRACK_COOKIE, path="/")
    messages.success(request, "Analytics tracking re-enabled on this device.")
    return resp


# -------------------------------------------------------------- Analytics ------


_VISITORS_SEEN_KEY = "visitors_last_viewed_at"


def _parse_iso(ts):
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


@staff_required
def analytics_visitors(request):
    """The Analytics -> Visitors page — a shell; the session list loads async from
    analytics_visitors_data (spinner in between)."""
    from siteadmin import umami

    return render(
        request,
        "siteadmin/visitors.html",
        {"configured": umami.is_configured(), "ranges": list(umami.RANGES)},
    )


@staff_required
def analytics_visitors_data(request):
    """JSON: live passthrough of Umami sessions for ?range= (72h|week|month|all),
    newest-first. Nothing is persisted (except the tiny "last seen" high-water mark
    below). The page paginates the returned list client-side."""
    from siteadmin import umami

    if not umami.is_configured():
        return JsonResponse({"ok": False, "error": "not_configured"}, status=200)
    range_key = request.GET.get("range", umami.DEFAULT_RANGE)
    if range_key not in umami.RANGES:
        range_key = umami.DEFAULT_RANGE
    try:
        sessions, truncated = umami.list_sessions(range_key)
    except umami.UmamiError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=200)

    # Per-session conversion + most-recent-visit duration (one events pass) —
    # best-effort; a hiccup must not blank the whole list.
    try:
        metrics = umami.session_metrics(range_key)
    except umami.UmamiError:
        metrics = {}

    # Visitors is about NEW visitors who landed on the homepage: keep only sessions
    # whose entry page is "/" AND that aren't pure logged-in members (guests + signup
    # sessions qualify). Only filter when metrics loaded, so an API hiccup shows
    # everything rather than nothing.
    if metrics:
        sessions = [
            s
            for s in sessions
            if (metrics.get(s.get("id")) or {}).get("entry_path") == "/"
            and not (metrics.get(s.get("id")) or {}).get("member_only")
        ]

    # "New since your last view": flag sessions whose latest activity is newer than
    # the high-water mark from the previous load, then advance the mark to the
    # newest activity actually shown (NOT to now) — so refreshing while waiting for
    # data can't skip past a session before you've seen it.
    seen = _parse_iso(Setting.get(_VISITORS_SEEN_KEY, ""))
    newest = seen
    for s in sessions:
        m = metrics.get(s.get("id")) or {}
        s["converted"] = bool(m.get("converted"))
        s["last_visit_seconds"] = m.get("last_visit_seconds")
        la = _parse_iso(s.get("lastAt"))
        s["is_new"] = bool(seen and la and la > seen)
        if la and (newest is None or la > newest):
            newest = la
    if newest and (seen is None or newest > seen):
        Setting.objects.update_or_create(
            key=_VISITORS_SEEN_KEY, defaults={"value": newest.isoformat()}
        )

    return JsonResponse(
        {
            "ok": True,
            "range": range_key,
            "truncated": truncated,
            "count": len(sessions),
            "sessions": sessions,
        }
    )


@staff_required
def analytics_session_activity(request, session_id):
    """JSON: one session's pages-visited + events, fetched on demand when a row
    is expanded (keeps the list view from firing a call per session)."""
    from siteadmin import umami

    if not umami.is_configured():
        return JsonResponse({"ok": False, "error": "not_configured"}, status=200)
    range_key = request.GET.get("range", umami.DEFAULT_RANGE)
    if range_key not in umami.RANGES:
        range_key = umami.DEFAULT_RANGE
    try:
        data = umami.session_activity(str(session_id), range_key)
    except umami.UmamiError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=200)
    return JsonResponse({"ok": True, **data})


# ---------------------------------------------------------------- Users --------

# A user counts as "online now" if seen within this many minutes (last_seen_at is
# stamped no more than once/min by ops.LastSeenMiddleware, so this stays accurate).
ONLINE_WINDOW_MINUTES = 5


@staff_required
def users_list(request):
    users = list(
        User.objects.order_by("email").annotate(
            films_logged=Count("films_seen", distinct=True),
            goals_set=Count("goals", distinct=True),
        )
    )
    # provider names per user (avoids N+1)
    logins = {}
    for sa in SocialAccount.objects.all():
        logins.setdefault(sa.user_id, []).append(sa.provider)
    # "online now" = seen within the window (last_seen_at is stamped, throttled, by
    # ops.LastSeenMiddleware on each authenticated request).
    online_cutoff = timezone.now() - timedelta(minutes=ONLINE_WINDOW_MINUTES)
    for u in users:
        u.logins = sorted(logins.get(u.id, []))
        u.is_online = bool(u.last_seen_at and u.last_seen_at >= online_cutoff)
    return render(
        request,
        "siteadmin/users_list.html",
        {"users": users, "online_window": ONLINE_WINDOW_MINUTES},
    )


@staff_required
@require_POST
def user_toggle_active(request, pk):
    obj = get_object_or_404(User, pk=pk)
    if obj.pk == request.user.pk:
        messages.error(request, "You can't deactivate your own account.")
    else:
        obj.is_active = not obj.is_active
        obj.save(update_fields=["is_active"])
        messages.success(
            request,
            f"{'Activated' if obj.is_active else 'Deactivated'} {obj.email}.",
        )
    return redirect("siteadmin:users_list")


@staff_required
@require_POST
def user_delete(request, pk):
    obj = get_object_or_404(User, pk=pk)
    if obj.pk == request.user.pk:
        messages.error(request, "You can't delete your own account.")
    else:
        email = obj.email
        obj.delete()
        messages.success(request, f"Deleted {email}.")
    return redirect("siteadmin:users_list")


# ----------------------------------------------------- Profile questions -------


class ProfileQuestionForm(forms.ModelForm):
    class Meta:
        model = ProfileQuestion
        fields = ["question", "type"]
        widgets = {
            "question": forms.TextInput(attrs={"class": "form-control"}),
            "type": forms.Select(attrs={"class": "form-select"}),
        }


@staff_required
def profile_questions_list(request):
    questions = ProfileQuestion.objects.annotate(nanswers=Count("answers")).order_by(
        "type", "question"
    )
    return render(
        request, "siteadmin/profile_questions_list.html", {"questions": questions}
    )


@staff_required
def profile_question_form(request, pk=None):
    obj = get_object_or_404(ProfileQuestion, pk=pk) if pk else None
    if request.method == "POST":
        form = ProfileQuestionForm(request.POST, instance=obj)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request, f"{'Saved' if pk else 'Created'} question “{saved.question}.”"
            )
            return redirect("siteadmin:profile_questions_list")
        messages.error(request, "Please fix the errors below.")
    else:
        form = ProfileQuestionForm(instance=obj)
    return render(
        request, "siteadmin/profile_question_form.html", {"form": form, "obj": obj}
    )


@staff_required
@require_POST
def profile_question_delete(request, pk):
    obj = get_object_or_404(ProfileQuestion, pk=pk)
    label = obj.question
    obj.delete()  # cascades any user answers to this question
    messages.success(request, f"Deleted question “{label}.”")
    return redirect("siteadmin:profile_questions_list")


class TasteQuestionForm(forms.ModelForm):
    class Meta:
        model = TasteQuestion
        fields = ["question", "type", "is_active", "position"]
        widgets = {
            "question": forms.TextInput(attrs={"class": "form-control"}),
            "type": forms.Select(attrs={"class": "form-select"}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "position": forms.NumberInput(attrs={"class": "form-control"}),
        }


@staff_required
def taste_questions_list(request):
    questions = TasteQuestion.objects.annotate(nanswers=Count("answers")).order_by(
        "position", "question"
    )
    return render(
        request, "siteadmin/taste_questions_list.html", {"questions": questions}
    )


@staff_required
def taste_question_form(request, pk=None):
    obj = get_object_or_404(TasteQuestion, pk=pk) if pk else None
    if request.method == "POST":
        form = TasteQuestionForm(request.POST, instance=obj)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request, f"{'Saved' if pk else 'Created'} question “{saved.question}.”"
            )
            return redirect("siteadmin:taste_questions_list")
        messages.error(request, "Please fix the errors below.")
    else:
        form = TasteQuestionForm(instance=obj)
    return render(
        request, "siteadmin/taste_question_form.html", {"form": form, "obj": obj}
    )


@staff_required
@require_POST
def taste_question_delete(request, pk):
    obj = get_object_or_404(TasteQuestion, pk=pk)
    label = obj.question
    obj.delete()  # cascades any user answers to this question
    messages.success(request, f"Deleted question “{label}.”")
    return redirect("siteadmin:taste_questions_list")


# --------------------------------------------------------------- Lenses --------


class LensForm(forms.ModelForm):
    class Meta:
        model = Lens
        # slug is omitted on purpose — it's internal plumbing, auto-minted from
        # the name in Lens.save(). The admin never edits it.
        fields = ["name", "description"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 4}),
        }


@staff_required
def lenses_list(request):
    lenses = Lens.objects.annotate(ncol=Count("collections")).order_by("name")
    return render(request, "siteadmin/lenses_list.html", {"lenses": lenses})


@staff_required
def lens_form(request, pk=None):
    obj = get_object_or_404(Lens, pk=pk) if pk else None
    if request.method == "POST":
        form = LensForm(request.POST, instance=obj)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request, f"{'Saved' if pk else 'Created'} lens “{saved.name}.”"
            )
            return redirect("siteadmin:lenses_list")
        messages.error(request, "Please fix the errors below.")
    else:
        form = LensForm(instance=obj)
    return render(request, "siteadmin/lens_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def lens_delete(request, pk):
    obj = get_object_or_404(Lens, pk=pk)
    name = obj.name
    try:
        obj.delete()
        messages.success(request, f"Deleted lens “{name}.”")
    except ProtectedError:
        messages.error(
            request,
            f"Can't delete “{name}” — it still has Collections. Remove those first.",
        )
    return redirect("siteadmin:lenses_list")


# ----------------------------------------------------------- Collections -------


class CollectionForm(forms.ModelForm):
    class Meta:
        model = Collection
        # Direct properties only. A Collection connects to exactly one Lens
        # (required FK, single-select) — never zero, never many. Its child
        # film memberships are managed elsewhere.
        # slug is omitted on purpose — internal plumbing, auto-minted from the
        # name in Collection.save() (unique within the Lens). Admin never edits it.
        fields = [
            "lens",
            "name",
            "description",
            "short_description",
            "is_spine",
        ]
        widgets = {
            "lens": forms.Select(attrs={"class": "form-select"}),
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 5}),
            "short_description": forms.Textarea(
                attrs={"class": "form-control", "rows": 2}
            ),
            "is_spine": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
        labels = {
            "is_spine": "Spine list (the single all-time “Greatest Films” List)",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lens"].queryset = Lens.objects.order_by("name")
        self.fields["lens"].empty_label = "— Choose a Lens —"

    def clean_is_spine(self):
        is_spine = self.cleaned_data.get("is_spine")
        if is_spine:
            other = Collection.objects.filter(is_spine=True)
            if self.instance.pk:
                other = other.exclude(pk=self.instance.pk)
            existing = other.first()
            if existing:
                raise forms.ValidationError(
                    f"“{existing.name}” is already the spine list. Unset it there first — "
                    "only one Collection can be the spine."
                )
        return is_spine


@staff_required
def collections_list(request):
    from ai.pipeline import reap_stalled_builds

    # Clear out any builds whose worker thread died so they don't linger as
    # "Processing" rows forever.
    reap_stalled_builds()
    collections = list(
        Collection.objects.select_related("lens")
        .annotate(nfilm=Count("memberships"))
        # lens first (so the groupby below stays contiguous), then newest-first
        # within each lens group.
        .order_by("lens__name", "-created_at")
    )
    # Grouped by Lens for the list view (a section header per lens).
    collection_groups = [
        {"lens": lens_name, "items": list(items)}
        for lens_name, items in groupby(collections, key=lambda c: c.lens.name)
    ]
    # In-progress AI builds have no Collection row yet — surface them as
    # "Processing" rows that link back to their (otherwise ephemeral) build page.
    in_progress = (
        Orchestration.objects.filter(
            kind=Orchestration.Kind.COLLECTION_BUILD,
            status__in=[
                Orchestration.Status.PENDING,
                Orchestration.Status.CURATING,
                Orchestration.Status.SYNTHESIZING,
                Orchestration.Status.RESOLVING_FILMS,
            ],
            collection__isnull=True,
        )
        .select_related("lens")
        .order_by("-created_at")
    )
    builds = [
        {
            "pk": o.pk,
            "name": (o.description or "").split(" — ", 1)[0] or "Untitled",
            "lens": o.lens.name if o.lens else "—",
            "status_display": o.get_status_display(),
        }
        for o in in_progress
    ]
    return render(
        request,
        "siteadmin/collections_list.html",
        {
            "collections": collections,
            "collection_groups": collection_groups,
            "builds": builds,
        },
    )


class CollectionBuildForm(forms.Form):
    """AI collection creation, driven entirely by ``ai.lenses.LENSES``. The form
    carries every lens's inputs (namespaced ``<slug>__<key>``); the template
    reveals only the selected lens's group; clean() enforces that lens's
    required fields; values_for_lens() returns the pipeline's values dict."""

    lens = forms.ChoiceField(
        widget=forms.Select(attrs={"class": "form-select", "id": "id_lens"})
    )
    # List-only: skip the in-app AI build and hand back copy-paste prompts +
    # a JSON upload instead (the manual builder). Rendered inside the List group.
    manual = forms.BooleanField(
        required=False,
        label="Construct this list manually",
        widget=forms.CheckboxInput(
            attrs={"class": "form-check-input", "id": "id_manual"}
        ),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        names = {
            lens.slug: lens.name for lens in Lens.objects.filter(slug__in=LENSES.keys())
        }
        self.fields["lens"].choices = [("", "— Choose a Lens —")] + [
            (slug, names.get(slug, slug.title())) for slug in LENSES if slug in names
        ]
        for slug, cfg in LENSES.items():
            for f in cfg["fields"]:
                self.fields[f"{slug}__{f['key']}"] = forms.CharField(
                    required=False,
                    label=f["label"],
                    widget=self._widget(slug, f),
                    initial=f.get("default"),
                )

    @staticmethod
    def _widget(slug, f):
        attrs = {"class": "form-control", "data-lens-input": slug}
        if f["widget"] == "textarea":
            attrs["rows"] = 3 if f["key"] == "instructions" else 5
            return forms.Textarea(attrs=attrs)
        if f["widget"] == "number":
            attrs["min"] = 1
            return forms.NumberInput(attrs=attrs)
        return forms.TextInput(attrs=attrs)

    def clean(self):
        cleaned = super().clean()
        slug = cleaned.get("lens")
        cfg = LENSES.get(slug)
        if slug and not cfg:
            self.add_error("lens", "This lens can't be built yet.")
        if cfg:
            for f in cfg["fields"]:
                if (
                    f["required"]
                    and not (cleaned.get(f"{slug}__{f['key']}") or "").strip()
                ):
                    self.add_error(f"{slug}__{f['key']}", "This field is required.")
            # Duplicate-name guard for Movements/Auteurs: don't create a second
            # collection with the same name in the same lens (a Movement and a
            # List may still share a name — those are disambiguated by lens).
            if slug in ("movements", "auteurs"):
                name = (cleaned.get(f"{slug}__name") or "").strip()
                if (
                    name
                    and Collection.objects.filter(
                        lens__slug=slug, name__iexact=name
                    ).exists()
                ):
                    self.add_error(
                        f"{slug}__name",
                        f"A {slug[:-1]} named “{name}” already exists.",
                    )
        return cleaned

    def values_for_lens(self):
        slug = self.cleaned_data["lens"]
        return {
            f["key"]: (self.cleaned_data.get(f"{slug}__{f['key']}") or "").strip()
            for f in LENSES[slug]["fields"]
        }


def _collection_build_groups(form):
    """Bound fields grouped by lens, for the dynamic template (shown/hidden by JS)."""
    return [
        {
            "slug": slug,
            "fields": [
                {"bf": form[f"{slug}__{f['key']}"], "required": f["required"]}
                for f in cfg["fields"]
            ],
        }
        for slug, cfg in LENSES.items()
    ]


@staff_required
def collection_new(request):
    """Kick off an async AI collection build, then hand off to the live build
    page (which polls for progress and shows the final summary)."""
    from ai import pipeline

    if request.method == "POST":
        form = CollectionBuildForm(request.POST)
        if form.is_valid():
            lens = Lens.objects.get(slug=form.cleaned_data["lens"])
            values = form.values_for_lens()
            # Manual List path: don't run the AI pipeline — hand back the two
            # copy-paste prompts (curation + synthesis) and a JSON upload.
            if form.cleaned_data["lens"] == "lists" and form.cleaned_data.get("manual"):
                try:
                    curation_prompt, synthesis_prompt = pipeline.build_manual_prompts(
                        lens, values
                    )
                except Prompt.DoesNotExist:
                    messages.error(
                        request,
                        "The manual List prompts aren't configured "
                        "(lists_manual_curation / lists_manual_synthesis).",
                    )
                    return redirect("siteadmin:collection_create")
                return render(
                    request,
                    "siteadmin/collection_manual.html",
                    {
                        "list_name": values.get("name", ""),
                        "film_count": values.get("film_count", ""),
                        "curation_prompt": curation_prompt,
                        "synthesis_prompt": synthesis_prompt,
                    },
                )
            orch = pipeline.start_collection_build_async(lens, values)
            return redirect("siteadmin:collection_build", pk=orch.pk)
        messages.error(request, "Please fix the errors below.")
    else:
        form = CollectionBuildForm()
    return render(
        request,
        "siteadmin/collection_new.html",
        {"form": form, "field_groups": _collection_build_groups(form)},
    )


@staff_required
@require_POST
def collection_manual_ingest(request):
    """Ingest an uploaded manual-List JSON file: parse + validate, then kick off
    the async resolve+create (reusing the automated build/summary UI)."""
    from ai import pipeline

    upload = request.FILES.get("json_file")
    if not upload:
        messages.error(request, "Choose a .json file to upload.")
        return redirect("siteadmin:collection_create")
    try:
        raw = upload.read().decode("utf-8")
    except (UnicodeDecodeError, ValueError):
        messages.error(request, "That file isn't valid UTF-8 text.")
        return redirect("siteadmin:collection_create")
    try:
        name, synth = pipeline.parse_manual_list_json(raw)
    except Exception as exc:
        messages.error(request, f"That JSON couldn't be used — {exc}")
        return redirect("siteadmin:collection_create")
    # Refuse a list that came back bigger than the target the editor asked for
    # (the target is carried through as a hidden field on the builder page).
    cap = request.POST.get("max_films", "").strip()
    if cap.isdigit() and len(synth["films"]) > int(cap):
        messages.error(
            request,
            f"The uploaded list has {len(synth['films'])} films but the target was "
            f"{cap}. Trim it to {cap} or fewer and re-upload.",
        )
        return redirect("siteadmin:collection_create")
    lens = Lens.objects.get(slug="lists")
    orch = pipeline.start_manual_ingest_async(lens, name, synth)
    messages.success(request, f"Building “{name}” from your upload…")
    return redirect("siteadmin:collection_build", pk=orch.pk)


@staff_required
def collection_build(request, pk):
    """The live build page. While running, it polls collection_build_status and
    renders progress; once terminal it renders the summary or the error."""
    from ai.pipeline import reap_stalled_builds

    reap_stalled_builds(pk=pk)
    orch = get_object_or_404(Orchestration, pk=pk)
    terminal = orch.status in (
        Orchestration.Status.COMPLETED,
        Orchestration.Status.FAILED,
        Orchestration.Status.REJECTED,
    )
    return render(
        request,
        "siteadmin/collection_build.html",
        {
            "orch": orch,
            "terminal": terminal,
            "result": orch.result or {},
        },
    )


@staff_required
def collection_build_status(request, pk):
    """JSON poll endpoint for the build page."""
    from ai.pipeline import reap_stalled_builds

    # Self-heal: if this build's worker thread died (process restart mid-run), the
    # poll is what notices — reap it so the page stops spinning and shows why.
    reap_stalled_builds(pk=pk)
    orch = get_object_or_404(Orchestration, pk=pk)
    terminal = orch.status in (
        Orchestration.Status.COMPLETED,
        Orchestration.Status.FAILED,
        Orchestration.Status.REJECTED,
    )
    return JsonResponse(
        {
            "terminal": terminal,
            "status": orch.status,
            "status_display": orch.get_status_display(),
            "progress": orch.progress or [],
            "error": orch.error,
        }
    )


@staff_required
@require_POST
def collection_build_kill(request, pk):
    """Kill a running build from its build page. Flips the job to FAILED so the
    worker unwinds at its next stage boundary and the UI stops spinning; a no-op
    if the build already finished."""
    from ai.pipeline import cancel_build

    get_object_or_404(Orchestration, pk=pk)  # 404 for an unknown build
    if cancel_build(pk):
        messages.success(request, "Build cancelled.")
    else:
        messages.info(request, "That build had already finished — nothing to cancel.")
    return redirect("siteadmin:collection_build", pk=pk)


@staff_required
def collection_form(request, pk=None):
    obj = get_object_or_404(Collection, pk=pk) if pk else None
    if request.method == "POST":
        form = CollectionForm(request.POST, instance=obj)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request, f"{'Saved' if pk else 'Created'} collection “{saved.name}.”"
            )
            return redirect("siteadmin:collections_list")
        messages.error(request, "Please fix the errors below.")
    else:
        form = CollectionForm(instance=obj)
    # The films in this collection (edit view only) — listed with a link out.
    films = (
        obj.memberships.select_related("film").order_by("film__title") if obj else None
    )
    return render(
        request,
        "siteadmin/collection_form.html",
        {"form": form, "obj": obj, "films": films},
    )


@staff_required
@require_POST
def collection_delete(request, pk):
    obj = get_object_or_404(Collection, pk=pk)
    name = obj.name
    from scoring.mutations import delete_collection

    delete_collection(obj, actor=request.user)
    messages.success(request, f"Deleted collection “{name}.”")
    return redirect("siteadmin:collections_list")


# ---------------------------------------------------------------- Films --------
# Films are TMDB-sourced: their TMDB fields are a refreshable cache, never
# hand-authored (a manual edit would be clobbered on the next resync). So the
# Films node is CRUD-around-TMDB: add/refresh go through ``sync_film`` (which
# hard-fails a film with no TMDB release date), and there is no free-text edit.

# A film's TMDB cache is stale once older than the 6-month retention rule.
_STALE_AFTER = timedelta(days=182)


@staff_required
def films_list(request):
    q = (request.GET.get("q") or "").strip()
    films = Film.objects.annotate(
        nmemb=Count("memberships", distinct=True),
        nseen=Count("seen_by", distinct=True),
    )
    if q:
        films = films.filter(
            Q(title__icontains=q)
            | Q(alternate_title__icontains=q)
            | Q(director__icontains=q)
        )
    films = films.order_by("title", "release_date")
    cutoff = timezone.now() - _STALE_AFTER
    for f in films:
        f.is_stale = f.tmdb_synced_at < cutoff
    return render(request, "siteadmin/films_list.html", {"films": films, "q": q})


@staff_required
def film_add(request):
    """Search TMDB by title (GET ?q=) so an admin can find the id to ingest."""
    q = (request.GET.get("q") or "").strip()
    results = []
    error = None
    if q:
        try:
            raw = tmdb.search_movie(q)
        except tmdb.TMDBError as exc:
            error = str(exc)
            raw = []
        existing = set(
            Film.objects.filter(
                tmdb_id__in=[r.get("id") for r in raw if r.get("id")]
            ).values_list("tmdb_id", flat=True)
        )
        results.extend(
            {
                "tmdb_id": r.get("id"),
                "title": r.get("title") or r.get("original_title") or "",
                "year": (r.get("release_date") or "")[:4],
                "poster_url": (
                    f"https://image.tmdb.org/t/p/w92{r.get('poster_path')}"
                    if r.get("poster_path")
                    else ""
                ),
                "in_db": r.get("id") in existing,
            }
            for r in raw
        )
    return render(
        request, "siteadmin/film_add.html", {"q": q, "results": results, "error": error}
    )


@staff_required
@require_POST
def film_sync(request):
    """Ingest (or re-ingest) one film by TMDB id via ``sync_film``."""
    raw_id = (request.POST.get("tmdb_id") or "").strip()
    try:
        tmdb_id = int(raw_id)
    except ValueError:
        messages.error(request, f"“{raw_id}” is not a valid TMDB id.")
        return redirect("siteadmin:film_add")
    try:
        film, created = tmdb.sync_film(tmdb_id)
    except tmdb.TMDBError as exc:
        messages.error(request, f"Couldn't add TMDB {tmdb_id}: {exc}")
        return redirect("siteadmin:film_add")
    messages.success(
        request,
        f"{'Added' if created else 'Already present — refreshed'} “{film.title}.”",
    )
    return redirect("siteadmin:films_list")


@staff_required
@require_POST
def film_refresh(request, pk):
    """Re-pull an existing film's TMDB cache."""
    film = get_object_or_404(Film, pk=pk)
    try:
        film, _ = tmdb.sync_film(film.tmdb_id)
    except tmdb.TMDBError as exc:
        messages.error(request, f"Couldn't refresh “{film.title}”: {exc}")
    else:
        messages.success(request, f"Refreshed “{film.title}” from TMDB.")
    return redirect("siteadmin:films_list")


@staff_required
@require_POST
def film_delete(request, pk):
    film = get_object_or_404(Film, pk=pk)
    title = film.title
    film.delete()
    messages.success(request, f"Deleted “{title}.”")
    return redirect("siteadmin:films_list")


@staff_required
def film_collections(request, pk):
    """JSON: the collections a film is in, plus the ones it could be added to.
    Backs the membership modal on the films list."""
    film = get_object_or_404(Film, pk=pk)
    memberships = (
        CollectionFilm.objects.filter(film=film)
        .select_related("collection", "collection__lens")
        .order_by("collection__lens__name", "collection__name")
    )
    in_ids = [m.collection_id for m in memberships]
    available = (
        Collection.objects.select_related("lens")
        .exclude(pk__in=in_ids)
        .order_by("lens__name", "name")
    )
    return JsonResponse(
        {
            "film_title": film.title,
            "memberships": [
                {
                    "id": m.collection_id,
                    "name": m.collection.name,
                    "lens": m.collection.lens.name,
                }
                for m in memberships
            ],
            "available": [
                {"id": c.pk, "name": c.name, "lens": c.lens.name} for c in available
            ],
        }
    )


@staff_required
@require_POST
def film_collection_add(request, pk):
    film = get_object_or_404(Film, pk=pk)
    col = get_object_or_404(Collection, pk=request.POST.get("collection"))
    from scoring.mutations import add_membership

    add_membership(col, film, actor=request.user)
    return JsonResponse({"ok": True})


@staff_required
@require_POST
def film_collection_remove(request, pk):
    film = get_object_or_404(Film, pk=pk)
    col = get_object_or_404(Collection, pk=request.POST.get("collection"))
    from scoring.mutations import remove_membership

    remove_membership(col, film, actor=request.user)
    return JsonResponse({"ok": True})


# ------------------------------------------------------------------ LLMs --------
# The models we call in the AI pipeline — one row per platform, looked up by
# platform. Editing `model` here upgrades that step with no code change.


class LLMForm(forms.ModelForm):
    class Meta:
        model = LLM
        fields = ["platform", "model", "platform_console_url", "api_key"]
        widgets = {
            "platform": forms.Select(attrs={"class": "form-select"}),
            "model": forms.TextInput(attrs={"class": "form-control"}),
            "platform_console_url": forms.URLInput(
                attrs={"class": "form-control", "placeholder": "https://…"}
            ),
            # PasswordInput(render_value=False): never echo the stored key back
            # into the HTML; on edit, leaving it blank keeps the existing key.
            "api_key": forms.PasswordInput(
                render_value=False,
                attrs={"class": "form-control", "autocomplete": "new-password"},
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["api_key"].required = False
        if self.instance and self.instance.pk and self.instance.api_key:
            self.fields["api_key"].widget.attrs["placeholder"] = "••••••••••••••••"

    def clean_api_key(self):
        # Blank on edit → preserve the existing key (form cleaning runs before
        # _post_clean sets the instance, so self.instance still holds the old value).
        val = self.cleaned_data.get("api_key", "")
        if not val and self.instance and self.instance.pk:
            return self.instance.api_key
        return val


@staff_required
def llms_list(request):
    llms = LLM.objects.annotate(nlogs=Count("logs")).order_by("platform")
    return render(request, "siteadmin/llms_list.html", {"llms": llms})


@staff_required
def llm_form(request, pk=None):
    obj = get_object_or_404(LLM, pk=pk) if pk else None
    if request.method == "POST":
        form = LLMForm(request.POST, instance=obj)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request,
                f"{'Saved' if pk else 'Added'} {saved.get_platform_display()} model “{saved.model}.”",
            )
            return redirect("siteadmin:llms_list")
        messages.error(request, "Please fix the errors below.")
    else:
        form = LLMForm(instance=obj)
    return render(request, "siteadmin/llm_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def llm_test(request, pk):
    """Send a one-off test prompt to this LLM. Returns JSON for the AJAX button
    (rendered as a toast); falls back to a flash + redirect without JS."""
    from ai.integrations import test_llm

    llm = get_object_or_404(LLM, pk=pk)
    status, message = test_llm(llm)

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({"status": status, "message": message})

    # No-JS fallback.
    {"ok": messages.success, "warn": messages.warning}.get(status, messages.error)(
        request, message
    )
    return redirect("siteadmin:llm_edit", pk=pk)


@staff_required
@require_POST
def llm_delete(request, pk):
    obj = get_object_or_404(LLM, pk=pk)
    label = f"{obj.get_platform_display()} · {obj.model}"
    try:
        obj.delete()
        messages.success(request, f"Deleted {label}.")
    except ProtectedError:
        messages.error(
            request,
            f"Can't delete {label} — it has call logs. That history is kept on "
            "purpose; edit the model name instead of deleting.",
        )
    return redirect("siteadmin:llms_list")


# --------------------------------------------------------------- Prompts -------
# Editable LLM prompts — no prompt text is hardcoded in source; the pipeline
# loads them by name at runtime.


class PromptForm(forms.ModelForm):
    class Meta:
        model = Prompt
        fields = ["name", "description", "primary_llm", "secondary_llm", "body"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.TextInput(attrs={"class": "form-control"}),
            "primary_llm": forms.Select(attrs={"class": "form-select"}),
            "secondary_llm": forms.Select(attrs={"class": "form-select"}),
            "body": forms.Textarea(
                attrs={"class": "form-control font-monospace", "rows": 20}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Both LLMs are optional: pipeline prompts attach one or two, but the
        # manual-List prompts (run by hand outside the app) attach none.
        self.fields["primary_llm"].required = False
        self.fields["primary_llm"].empty_label = "— None —"
        self.fields["secondary_llm"].required = False
        self.fields["secondary_llm"].empty_label = "— None —"

    def clean(self):
        cleaned = super().clean()
        primary = cleaned.get("primary_llm")
        secondary = cleaned.get("secondary_llm")
        if primary and secondary and primary == secondary:
            self.add_error(
                "secondary_llm", "Secondary must be a different LLM than primary."
            )
        return cleaned


@staff_required
def prompts_list(request):
    prompts = Prompt.objects.select_related("primary_llm", "secondary_llm").order_by(
        "name"
    )
    return render(request, "siteadmin/prompts_list.html", {"prompts": prompts})


@staff_required
def prompt_form(request, pk=None):
    obj = get_object_or_404(Prompt, pk=pk) if pk else None
    if request.method == "POST":
        form = PromptForm(request.POST, instance=obj)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request, f"{'Saved' if pk else 'Created'} prompt “{saved.name}.”"
            )
            return redirect("siteadmin:prompts_list")
        messages.error(request, "Please fix the errors below.")
    else:
        form = PromptForm(instance=obj)
    return render(request, "siteadmin/prompt_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def prompt_delete(request, pk):
    obj = get_object_or_404(Prompt, pk=pk)
    name = obj.name
    obj.delete()
    messages.success(request, f"Deleted prompt “{name}.”")
    return redirect("siteadmin:prompts_list")


# ------------------------------------------------------------- Exchanges -------
# Read-only viewer over Orchestrations (each an "exchange") and their LLMLog
# legs (each a to_llm / from_llm record).

_STATUS_BADGE = {
    "completed": "success",
    "failed": "danger",
    "rejected": "warning",
}


def _status_badge(status):
    return _STATUS_BADGE.get(status, "secondary")


@staff_required
def exchanges_list(request):
    qs = (
        Orchestration.objects.annotate(nlegs=Count("logs"))
        .prefetch_related("logs__llm")
        .order_by("-created_at")
    )
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    for o in page:
        tokens, platforms = 0, []
        for leg in o.logs.all():
            tokens += (leg.input_tokens or 0) + (leg.output_tokens or 0)
            name = leg.llm.get_platform_display()
            if name not in platforms:
                platforms.append(name)
        o.total_tokens = tokens
        o.platforms = platforms
        o.status_badge = _status_badge(o.status)
    return render(request, "siteadmin/exchanges_list.html", {"page": page})


@staff_required
def exchange_detail(request, pk):
    orch = get_object_or_404(
        Orchestration.objects.select_related("lens", "collection"), pk=pk
    )
    orch.status_badge = _status_badge(orch.status)
    legs = list(orch.logs.select_related("llm").order_by("timestamp", "id"))
    total_tokens = sum(
        (leg.input_tokens or 0) + (leg.output_tokens or 0) for leg in legs
    )
    return render(
        request,
        "siteadmin/exchange_detail.html",
        {"orch": orch, "legs": legs, "total_tokens": total_tokens},
    )


# ── Scoring weights ──────────────────────────────────────────────────────────
_WEIGHT_FIELDS = [
    "base_z",
    "movement_weight",
    "list_weight",
    "spine_premium",
    "completion_auteur",
    "completion_movement",
    "completion_list",
    "completion_spine",
]


class ScoringWeightsForm(forms.ModelForm):
    class Meta:
        model = ScoringWeightsVersion
        fields = [*_WEIGHT_FIELDS, "note"]
        widgets = {
            **{
                f: forms.NumberInput(
                    attrs={"class": "form-control", "step": "any", "min": "0"}
                )
                for f in _WEIGHT_FIELDS
            },
            "note": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "why this recalibration (optional)",
                }
            ),
        }


@staff_required
def scoring_weights(request):
    """Edit the tunable Cinephilia Score weights. Saving inserts a NEW immutable
    version (never edits the current one) and recalibrates every user's score +
    ledger via the service layer. Shows a live ceiling/example preview."""
    current = ScoringWeightsVersion.current()
    if request.method == "POST":
        form = ScoringWeightsForm(request.POST)  # a new version, not an edit
        if form.is_valid():
            from scoring.mutations import apply_weights

            apply_weights(form.cleaned_data, actor=request.user)
            messages.success(
                request, "New weights version saved — scores recalibrated."
            )
            return redirect("siteadmin:scoring_weights")
        messages.error(request, "Please fix the errors below.")
    else:
        form = ScoringWeightsForm(
            initial={f: getattr(current, f) for f in _WEIGHT_FIELDS}
        )

    stats = catalog_stats()
    return render(
        request,
        "siteadmin/scoring_weights.html",
        {
            "form": form,
            "stats": stats,
            "example": example_values(),
        },
    )


# ── General settings (key/value) ─────────────────────────────────────────────
class SettingForm(forms.ModelForm):
    class Meta:
        model = Setting
        fields = ["key", "value"]
        widgets = {
            "key": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "e.g. canon_hero_titles"}
            ),
            "value": forms.Textarea(attrs={"class": "form-control", "rows": 6}),
        }
        help_texts = {
            "value": "Free text. For a multi-value key, add one value per line. Leading "
            "and trailing white spaces are stripped.",
        }


@staff_required
def settings_list(request):
    settings = Setting.objects.all()
    return render(request, "siteadmin/settings_list.html", {"settings": settings})


@staff_required
def config_health(request):
    """Per-type view of the DB-backed config this environment must have vs. what's
    actually present — so config set up in one environment (dev) but forgotten in
    another (prod) is visible at a glance. Same source of truth as the
    `check_config` deploy gate (`ops.config_manifest`)."""
    from itertools import groupby

    from ops.config_manifest import SEEDED, evaluate

    rows = sorted(evaluate(), key=lambda r: (r["category"], r["label"]))
    groups = []
    for category, items in groupby(rows, key=lambda r: r["category"]):
        items = list(items)
        groups.append(
            {
                "category": category,
                "items": items,
                "missing": sum(1 for r in items if not r["ok"]),
            }
        )
    return render(
        request,
        "siteadmin/config_health.html",
        {
            "groups": groups,
            "seeded_missing": sum(
                1 for r in rows if not r["ok"] and r["kind"] == SEEDED
            ),
            "env_missing": sum(1 for r in rows if not r["ok"] and r["kind"] != SEEDED),
            "ok_count": sum(1 for r in rows if r["ok"]),
            "total": len(rows),
        },
    )


@staff_required
def setting_form(request, pk=None):
    obj = get_object_or_404(Setting, pk=pk) if pk else None
    if request.method == "POST":
        form = SettingForm(request.POST, instance=obj)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request, f"{'Saved' if pk else 'Created'} setting “{saved.key}.”"
            )
            return redirect("siteadmin:settings_list")
        messages.error(request, "Please fix the errors below.")
    else:
        form = SettingForm(instance=obj)
    return render(request, "siteadmin/setting_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def setting_delete(request, pk):
    obj = get_object_or_404(Setting, pk=pk)
    key = obj.key
    obj.delete()
    messages.success(request, f"Deleted setting “{key}.”")
    return redirect("siteadmin:settings_list")


# ------------------------------------------------------------------ Jobs -------
# A single place to see and run the project's management commands (jobs) — e.g.
# recompute_scores. Jobs are auto-discovered from the project's own apps so a new
# management command shows up here automatically; Django/third-party commands
# (migrate, flush, …) are never listed. Each run is captured and logged to
# ops.Log so the page can show a "last run" per job.

# Only surface commands defined by these (project) apps.
_JOB_APPS = {"accounts", "catalog", "scoring", "ops", "ai", "siteadmin"}


def _discover_jobs():
    jobs = []
    for name, app in sorted(get_commands().items()):
        if app not in _JOB_APPS:
            continue
        try:
            help_text = (load_command_class(app, name).help or "").strip()
        except Exception:
            help_text = ""
        jobs.append({"name": name, "app": app, "help": help_text})
    return jobs


@staff_required
def jobs_list(request):
    jobs = _discover_jobs()
    for j in jobs:
        j["last_run"] = (
            Log.objects.filter(source=j["name"]).order_by("-created_at").first()
        )
    return render(request, "siteadmin/jobs_list.html", {"jobs": jobs})


@staff_required
@require_POST
def job_run(request, name):
    """Run one management command synchronously, capture its output, log it, and
    return the result as JSON. Suitable for quick jobs; a long job blocks the
    request (move those to a background worker later)."""
    if name not in {j["name"] for j in _discover_jobs()}:
        return JsonResponse({"ok": False, "error": "Unknown job."}, status=404)

    buf = StringIO()
    started = timezone.now()
    ok, err = True, ""
    try:
        call_command(name, stdout=buf, stderr=buf)
    except Exception as exc:  # a failing job must not 500 the console
        ok, err = False, str(exc)
    duration = round((timezone.now() - started).total_seconds(), 2)
    output = buf.getvalue().strip()

    # Some jobs record their own ops.Log row (so their SCHEDULED runs are tracked,
    # not just admin-button runs). If the command already logged during this run,
    # don't write a duplicate.
    if not Log.objects.filter(source=name, created_at__gte=started).exists():
        Log.objects.create(
            source=name,
            result=Log.Result.SUCCESS if ok else Log.Result.ERROR,
            message=("\n".join(p for p in (output, err) if p)).strip()[:5000],
        )
    return JsonResponse(
        {"ok": ok, "output": output, "error": err, "duration": duration}
    )


# ------------------------------------------------------- Homepage banners ------
# Admin-uploaded hero images for the marketing homepage (catalog.HeroImage).
# Each active row joins the built-in HERO_MEDIA stills in the random rotation.


class HeroImageForm(forms.ModelForm):
    # Provenance link — REQUIRED in the form (the model field is blank-able only
    # so the column migrates onto existing rows). Kept as a rights record.
    source_url = forms.URLField(
        required=True,
        widget=forms.URLInput(
            attrs={
                "class": "form-control",
                "placeholder": "https://… (where this image is from)",
            }
        ),
    )

    class Meta:
        model = HeroImage
        fields = [
            "image",
            "credit",
            "credit_color",
            "source_url",
            "alt",
            "focus",
            "is_active",
        ]
        widgets = {
            "image": forms.ClearableFileInput(
                attrs={"class": "form-control", "accept": "image/*"}
            ),
            "credit": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "The Cabinet of Dr. Caligari · 1920",
                }
            ),
            # Standard native color picker for the overlaid credit text.
            "credit_color": forms.TextInput(
                attrs={"type": "color", "class": "form-control form-control-color"}
            ),
            "alt": forms.TextInput(attrs={"class": "form-control"}),
            "focus": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "50% 50%"}
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # On edit, keep the existing file when none is re-uploaded.
        if self.instance and self.instance.pk:
            self.fields["image"].required = False


@staff_required
def hero_images_list(request):
    from django.templatetags.static import static

    from catalog.views import HERO_MEDIA

    images = HeroImage.objects.all()
    # The built-in stills/clips shipped as static files — shown read-only so the
    # console reflects everything actually in the homepage rotation, not just the
    # DB-uploaded banners.
    builtins = [
        {
            "kind": m["kind"],
            "url": static(m["src"]),
            "credit": m["credit"],
            "alt": m["alt"],
            "focus": m["focus"],
            "source": m.get("source", ""),
        }
        for m in HERO_MEDIA
    ]
    return render(
        request,
        "siteadmin/hero_images_list.html",
        {"images": images, "builtins": builtins},
    )


@staff_required
def hero_image_form(request, pk=None):
    obj = get_object_or_404(HeroImage, pk=pk) if pk else None
    if request.method == "POST":
        form = HeroImageForm(request.POST, request.FILES, instance=obj)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request, f"{'Saved' if pk else 'Uploaded'} banner “{saved}.”"
            )
            return redirect("siteadmin:hero_images_list")
        messages.error(request, "Please fix the errors below.")
    else:
        form = HeroImageForm(instance=obj)
    return render(request, "siteadmin/hero_image_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def hero_image_delete(request, pk):
    obj = get_object_or_404(HeroImage, pk=pk)
    label = str(obj)
    obj.image.delete(save=False)  # drop the file from storage, then the row
    obj.delete()
    messages.success(request, f"Deleted banner “{label}.”")
    return redirect("siteadmin:hero_images_list")


# ------------------------------------------------------------------ Guide -------
# CRUD over the public /guide FAQ entries (ops.Faq). ``answer`` is Markdown (with
# some inline HTML and live {{token}} substitutions rendered by FaqListView).


class FaqForm(forms.ModelForm):
    class Meta:
        model = Faq
        fields = ["question", "order", "hidden", "icon", "answer"]
        widgets = {
            "question": forms.TextInput(attrs={"class": "form-control"}),
            "order": forms.NumberInput(attrs={"class": "form-control"}),
            "hidden": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "icon": forms.Textarea(
                attrs={
                    "class": "form-control font-monospace",
                    "rows": 4,
                    "placeholder": '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" …>…</svg>',
                }
            ),
            "answer": forms.Textarea(
                attrs={"class": "form-control font-monospace", "rows": 24}
            ),
        }


@staff_required
def faqs_list(request):
    faqs = Faq.objects.order_by("order", "id")
    return render(request, "siteadmin/faqs_list.html", {"faqs": faqs})


@staff_required
def faq_form(request, pk=None):
    obj = get_object_or_404(Faq, pk=pk) if pk else None
    if request.method == "POST":
        form = FaqForm(request.POST, instance=obj)
        if form.is_valid():
            form.save()
            messages.success(request, f"{'Saved' if pk else 'Created'} guide question.")
            return redirect("siteadmin:faqs_list")
        messages.error(request, "Please fix the errors below.")
    else:
        form = FaqForm(instance=obj)
    return render(request, "siteadmin/faq_form.html", {"form": form, "obj": obj})


@staff_required
@require_POST
def faq_delete(request, pk):
    obj = get_object_or_404(Faq, pk=pk)
    obj.delete()
    messages.success(request, "Deleted guide question.")
    return redirect("siteadmin:faqs_list")


# =========================================================== Editorial Voting ==


class NominationForm(forms.ModelForm):
    class Meta:
        model = Nomination
        fields = ["type", "name", "short_description", "url"]
        labels = {
            "type": "Lens type",
            "short_description": "Short description",
            "url": "Reference link",
        }
        widgets = {
            "type": forms.Select(attrs={"class": "form-select"}),
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "short_description": forms.Textarea(
                attrs={"class": "form-control", "rows": 3, "maxlength": 300}
            ),
            "url": forms.URLInput(
                attrs={"class": "form-control", "placeholder": "https://…"}
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Offer only the live Lens types (Movements / Auteurs / Lists).
        self.fields["type"].queryset = Lens.objects.exclude(
            slug__in=RETIRED_LENS_SLUGS
        ).order_by("name")


class PollForm(forms.ModelForm):
    class Meta:
        model = Poll
        fields = ["month", "status"]
        widgets = {
            "month": forms.DateInput(
                attrs={"type": "date", "class": "form-control"}, format="%Y-%m-%d"
            ),
            "status": forms.Select(attrs={"class": "form-select"}),
        }

    def clean_month(self):
        # A poll covers a whole month — snap any chosen day to the 1st (UTC).
        m = self.cleaned_data.get("month")
        return m.replace(day=1) if m else m


def _lens_nomination_groups(selected_ids=()):
    """Nominations grouped by live Lens type, each marked selected — for the poll
    form's attach checkboxes."""
    selected = set(selected_ids)
    groups = []
    for lens in Lens.objects.exclude(slug__in=RETIRED_LENS_SLUGS).order_by("name"):
        noms = [
            {"nom": n, "selected": n.id in selected}
            for n in Nomination.objects.filter(type=lens).order_by("name")
        ]
        groups.append({"lens": lens, "noms": noms})
    return groups


@staff_required
def nominations_list(request):
    # Nominations (reusable candidates) grouped by Lens…
    noms = list(
        Nomination.objects.select_related("type")
        .annotate(nvotes=Count("votes"))
        .order_by("type__name", "-created_at")
    )
    groups = [
        {"lens": lens, "noms": [n for n in noms if n.type_id == lens.id]}
        for lens in Lens.objects.exclude(slug__in=RETIRED_LENS_SLUGS).order_by("name")
    ]
    # …and the monthly Polls that organize them.
    polls = Poll.objects.annotate(nnoms=Count("nominations")).order_by("-month")
    return render(
        request,
        "siteadmin/nominations_list.html",
        {"groups": groups, "polls": polls},
    )


@staff_required
def nomination_form(request, pk=None):
    obj = get_object_or_404(Nomination, pk=pk) if pk else None
    if request.method == "POST":
        form = NominationForm(request.POST, instance=obj)
        if form.is_valid():
            saved = form.save()
            messages.success(
                request, f"{'Saved' if pk else 'Created'} nomination “{saved.name}.”"
            )
            return redirect("siteadmin:nominations_list")
        messages.error(request, "Please fix the errors below.")
    else:
        initial = {}
        if not obj and request.GET.get("type"):
            initial["type"] = request.GET["type"]
        form = NominationForm(instance=obj, initial=initial)
    return render(request, "siteadmin/nomination_form.html", {"form": form, "obj": obj})


@staff_required
def nomination_votes(request, pk):
    obj = get_object_or_404(Nomination.objects.select_related("type"), pk=pk)
    votes = obj.votes.select_related("user", "poll").order_by("-voted_at")
    return render(
        request, "siteadmin/nomination_votes.html", {"obj": obj, "votes": votes}
    )


@staff_required
@require_POST
def nomination_delete(request, pk):
    obj = get_object_or_404(Nomination, pk=pk)
    name = obj.name
    obj.delete()
    messages.success(request, f"Deleted nomination “{name}.”")
    return redirect("siteadmin:nominations_list")


# ── Monthly polls (managed inside the Nominations node) ─────────────────────


@staff_required
def poll_form(request, pk=None):
    obj = get_object_or_404(Poll, pk=pk) if pk else None
    if request.method == "POST":
        form = PollForm(request.POST, instance=obj)
        if form.is_valid():
            poll = form.save()
            # A poll's ballot = the nominations checked on the form.
            ids = [int(i) for i in request.POST.getlist("nominations") if i.isdigit()]
            poll.nominations.set(Nomination.objects.filter(id__in=ids))
            # Single-open invariant: opening this poll closes the others.
            if poll.status == Poll.Status.OPEN:
                Poll.objects.exclude(pk=poll.pk).filter(status=Poll.Status.OPEN).update(
                    status=Poll.Status.CLOSED
                )
            messages.success(
                request, f"{'Saved' if pk else 'Created'} poll “{poll.label}.”"
            )
            return redirect("siteadmin:nominations_list")
        messages.error(request, "Please fix the errors below.")
    else:
        form = PollForm(instance=obj)
    selected = list(obj.nominations.values_list("id", flat=True)) if obj else []
    return render(
        request,
        "siteadmin/poll_form.html",
        {"form": form, "obj": obj, "nom_groups": _lens_nomination_groups(selected)},
    )


@staff_required
@require_POST
def poll_toggle(request, pk):
    obj = get_object_or_404(Poll, pk=pk)
    if obj.status == Poll.Status.CLOSED:
        Poll.objects.exclude(pk=obj.pk).filter(status=Poll.Status.OPEN).update(
            status=Poll.Status.CLOSED
        )
        obj.status = Poll.Status.OPEN
    else:
        obj.status = Poll.Status.CLOSED
    obj.save(update_fields=["status", "updated_at"])
    opened = obj.status == Poll.Status.OPEN
    messages.success(request, f"{'Opened' if opened else 'Closed'} poll “{obj.label}.”")
    return redirect("siteadmin:nominations_list")


@staff_required
def poll_results(request, pk):
    obj = get_object_or_404(Poll, pk=pk)
    return render(
        request,
        "siteadmin/poll_results.html",
        {"poll": obj, "results": obj.results()},
    )


@staff_required
@require_POST
def poll_delete(request, pk):
    obj = get_object_or_404(Poll, pk=pk)
    label = obj.label
    obj.delete()
    messages.success(request, f"Deleted poll “{label}.”")
    return redirect("siteadmin:nominations_list")


# -------------------------------------------------- infra notifications --------


@staff_required
def infra_notifications(request):
    """The operational-alerts feed (e.g. failed AI jobs). Newest first, filterable
    by review status; each row is toggled reviewed/unreviewed manually."""
    status = request.GET.get("status", "all")
    qs = InfraNotification.objects.select_related("reviewed_by")
    if status in (InfraNotification.Status.NEW, InfraNotification.Status.REVIEWED):
        qs = qs.filter(status=status)
    return render(
        request,
        "siteadmin/infra_notifications.html",
        {
            "notes": list(qs),
            "status": status,
            "unreviewed": InfraNotification.objects.filter(
                status=InfraNotification.Status.NEW
            ).count(),
        },
    )


@staff_required
@require_POST
def infra_notification_toggle(request, pk):
    """Manually flip a notification between Unreviewed and Reviewed."""
    obj = get_object_or_404(InfraNotification, pk=pk)
    if obj.status == InfraNotification.Status.REVIEWED:
        obj.status = InfraNotification.Status.NEW
        obj.reviewed_at = None
        obj.reviewed_by = None
        messages.success(request, "Marked as unreviewed.")
    else:
        obj.status = InfraNotification.Status.REVIEWED
        obj.reviewed_at = timezone.now()
        obj.reviewed_by = request.user
        messages.success(request, "Marked as reviewed.")
    obj.save(update_fields=["status", "reviewed_at", "reviewed_by"])
    status = request.POST.get("status", "all")
    return redirect(f"{reverse('siteadmin:infra_notifications')}?status={status}")


# --------------------------------------------------------- campaigns -----------


@staff_required
def campaigns_list(request):
    """The campaign monitor/moderation queue. Filter by status (plus a
    'needs_action' shortcut for PASSED = awaiting enactment)."""
    status = request.GET.get("status", "all")
    qs = (
        Campaign.objects.select_related(
            "collection", "proposer", "remove_film", "new_film"
        )
        .annotate(nvotes=Count("votes"))
        .order_by("-created_at")
    )
    valid = {s.value for s in Campaign.Status}
    if status == "needs_action":
        qs = qs.filter(status=Campaign.Status.PASSED)
    elif status in valid:
        qs = qs.filter(status=status)
    return render(
        request,
        "siteadmin/campaigns_list.html",
        {
            "campaigns": list(qs),
            "status": status,
            "needs_action": Campaign.objects.filter(
                status=Campaign.Status.PASSED
            ).count(),
        },
    )


@staff_required
def campaign_detail(request, pk):
    campaign = get_object_or_404(
        Campaign.objects.select_related(
            "collection",
            "collection__lens",
            "proposer",
            "remove_film",
            "new_film",
            "orchestration",
        ),
        pk=pk,
    )
    return render(
        request,
        "siteadmin/campaign_detail.html",
        {
            "c": campaign,
            "reasons": campaign.reasons.all(),
            "voters": campaign.votes.select_related("user").order_by("-created_at"),
        },
    )


@staff_required
@require_POST
def campaign_enact(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    try:
        enact(campaign, actor=request.user)
        messages.success(
            request, f"Enacted campaign #{campaign.pk} — the collection was updated."
        )
    except EnactmentError as exc:
        messages.error(request, str(exc))
    except Exception as exc:  # TMDB/resolution errors etc. — surface, don't 500
        messages.error(request, f"Enactment failed: {exc}")
    return redirect("siteadmin:campaign_detail", pk=pk)


@staff_required
@require_POST
def campaign_withdraw(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    if campaign.is_terminal:
        messages.error(request, "This campaign is already closed.")
    else:
        campaign.status = Campaign.Status.WITHDRAWN
        campaign.save(update_fields=["status", "updated_at"])
        messages.success(request, f"Withdrew campaign #{campaign.pk}.")
    return redirect("siteadmin:campaign_detail", pk=pk)


@staff_required
@require_POST
def campaign_expire(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    if campaign.status != Campaign.Status.VOTING:
        messages.error(request, "Only a campaign in voting can be expired.")
    else:
        campaign.status = Campaign.Status.EXPIRED
        campaign.save(update_fields=["status", "updated_at"])
        messages.success(request, f"Ended voting for campaign #{campaign.pk}.")
    return redirect("siteadmin:campaign_detail", pk=pk)


@staff_required
@require_POST
def campaign_delete(request, pk):
    campaign = get_object_or_404(Campaign, pk=pk)
    campaign.delete()
    messages.success(request, f"Deleted campaign #{pk}.")
    return redirect("siteadmin:campaigns_list")


# ------------------------------------------------- campaign reasons ------------


class CampaignReasonForm(forms.ModelForm):
    class Meta:
        model = CampaignReason
        fields = ["campaign_type", "label", "description", "is_active"]
        labels = {"campaign_type": "Campaign type"}
        widgets = {
            "campaign_type": forms.Select(attrs={"class": "form-select"}),
            "label": forms.TextInput(attrs={"class": "form-control", "maxlength": 140}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }


def _unique_reason_code(label):
    """A URL-safe, unique ``code`` minted from a reason's label on create. The code
    is the permanent key, so it's never regenerated once set."""
    from django.utils.text import slugify

    base = (slugify(label) or "reason")[:46]
    code, n = base, 2
    while CampaignReason.objects.filter(code=code).exists():
        code = f"{base}-{n}"
        n += 1
    return code


@staff_required
def campaign_reasons_list(request):
    groups = [
        {
            "type": value,
            "label": label,
            "reasons": list(CampaignReason.objects.filter(campaign_type=value)),
        }
        for value, label in CampaignType.choices
    ]
    return render(request, "siteadmin/campaign_reasons_list.html", {"groups": groups})


@staff_required
def campaign_reason_form(request, pk=None):
    obj = get_object_or_404(CampaignReason, pk=pk) if pk else None
    if request.method == "POST":
        form = CampaignReasonForm(request.POST, instance=obj)
        if form.is_valid():
            reason = form.save(commit=False)
            if not reason.code:  # mint once, on create; never regenerate
                reason.code = _unique_reason_code(reason.label)
            reason.save()
            messages.success(
                request, f"{'Saved' if pk else 'Created'} reason “{reason.label}.”"
            )
            return redirect("siteadmin:campaign_reasons_list")
        messages.error(request, "Please fix the errors below.")
    else:
        initial = {}
        if not obj and request.GET.get("type"):
            initial["campaign_type"] = request.GET["type"]
        form = CampaignReasonForm(instance=obj, initial=initial)
    return render(
        request,
        "siteadmin/campaign_reason_form.html",
        {"form": form, "obj": obj},
    )


@staff_required
@require_POST
def campaign_reason_toggle(request, pk):
    obj = get_object_or_404(CampaignReason, pk=pk)
    obj.is_active = not obj.is_active
    obj.save(update_fields=["is_active", "updated_at"])
    messages.success(
        request, f"{'Activated' if obj.is_active else 'Retired'} “{obj.label}.”"
    )
    return redirect("siteadmin:campaign_reasons_list")


@staff_required
@require_POST
def campaign_reason_delete(request, pk):
    obj = get_object_or_404(CampaignReason, pk=pk)
    if obj.campaigns.exists():
        messages.error(
            request,
            "This reason is used by campaigns — retire it instead of deleting.",
        )
    else:
        label = obj.label
        obj.delete()
        messages.success(request, f"Deleted reason “{label}.”")
    return redirect("siteadmin:campaign_reasons_list")


@staff_required
@require_POST
def campaign_reason_reorder(request):
    """Persist a drag/drop reorder of one campaign_type's reasons. Body carries
    the type and its reason ids in the new order; positions are rewritten 0..n."""
    ctype = request.POST.get("type")
    if ctype not in CampaignType.values:
        return JsonResponse({"ok": False, "error": "Unknown type."}, status=400)
    ids = [int(x) for x in request.POST.getlist("ids") if x.isdigit()]
    # Only touch rows that actually belong to this type (ignore anything stray).
    valid = set(
        CampaignReason.objects.filter(id__in=ids, campaign_type=ctype).values_list(
            "id", flat=True
        )
    )
    with transaction.atomic():
        for pos, rid in enumerate(i for i in ids if i in valid):
            CampaignReason.objects.filter(pk=rid).update(position=pos)
    return JsonResponse({"ok": True})


# --------------------------------------------------------- Auteur sources ------
# Research holistic (career-spanning) sources for an Auteur, toward a Substack
# guide. Entered per-collection from the Collections list ("Substack Post"): an AI
# web-search run finds candidate articles/interviews/videos → keep/discard them +
# add your own → the "kept" set is the final list.


def _latest_orch(collection, kind):
    return (
        Orchestration.objects.filter(kind=kind, collection=collection)
        .order_by("-id")
        .first()
    )


_ORCH_TERMINAL = {
    Orchestration.Status.COMPLETED,
    Orchestration.Status.FAILED,
    Orchestration.Status.REJECTED,
}


@staff_required
def auteur_sources_detail(request, pk):
    collection = get_object_or_404(Collection, pk=pk, lens__slug="auteurs")
    # One flat list — discarded rows are shown struck-out, not in a separate bucket.
    sources = list(collection.auteur_sources.all())
    active_count = sum(1 for s in sources if s.status != AuteurSource.Status.DISCARDED)
    latest = _latest_orch(collection, Orchestration.Kind.AUTEUR_SOURCES)
    article_orch = _latest_orch(collection, Orchestration.Kind.AUTEUR_ARTICLE)
    article = getattr(collection, "auteur_article", None)
    return render(
        request,
        "siteadmin/auteur_sources.html",
        {
            "collection": collection,
            "sources": sources,
            "active_count": active_count,
            "has_sources": bool(sources),
            "latest": latest,
            "running": bool(latest and latest.status not in _ORCH_TERMINAL),
            "kinds": AuteurSource.Kind.choices,
            # Step 2 — build the article
            "article": article,
            "article_running": bool(
                article_orch and article_orch.status not in _ORCH_TERMINAL
            ),
            "article_latest": article_orch,
        },
    )


@staff_required
@require_POST
def auteur_sources_find(request, pk):
    collection = get_object_or_404(Collection, pk=pk, lens__slug="auteurs")
    from ai.auteur_sources import start_source_search_async

    start_source_search_async(collection)
    return redirect("siteadmin:auteur_sources_detail", pk=pk)


@staff_required
def auteur_sources_status(request, pk):
    """JSON poll for the detail page while a search runs."""
    collection = get_object_or_404(Collection, pk=pk, lens__slug="auteurs")
    latest = (
        Orchestration.objects.filter(
            kind=Orchestration.Kind.AUTEUR_SOURCES, collection=collection
        )
        .order_by("-id")
        .first()
    )
    if not latest:
        return JsonResponse({"terminal": True, "status": "", "found": 0})
    terminal = latest.status in (
        Orchestration.Status.COMPLETED,
        Orchestration.Status.FAILED,
        Orchestration.Status.REJECTED,
    )
    return JsonResponse(
        {
            "terminal": terminal,
            "status": latest.status,
            "status_display": latest.get_status_display(),
            "error": latest.error,
            "found": (latest.result or {}).get("found", 0),
            "created": (latest.result or {}).get("created", 0),
        }
    )


@staff_required
@require_POST
def auteur_source_action(request, pk):
    """Keep / discard / restore-to-candidate a single source, or delete it."""
    source = get_object_or_404(AuteurSource, pk=pk)
    cid = source.collection_id
    action = request.POST.get("action", "")
    if action == "delete":
        source.delete()
    elif action in {
        AuteurSource.Status.KEPT,
        AuteurSource.Status.DISCARDED,
        AuteurSource.Status.CANDIDATE,
    }:
        source.status = action
        source.save(update_fields=["status"])
    return redirect("siteadmin:auteur_sources_detail", pk=cid)


@staff_required
@require_POST
def auteur_source_add(request, pk):
    """Manually add a source link — kept by default (you added it on purpose)."""
    collection = get_object_or_404(Collection, pk=pk, lens__slug="auteurs")
    url = (request.POST.get("url") or "").strip()
    title = (request.POST.get("title") or "").strip()
    kind = (request.POST.get("kind") or "").strip()
    if kind not in dict(AuteurSource.Kind.choices):
        kind = AuteurSource.Kind.OTHER
    if not url.startswith("http") or not title:
        messages.error(request, "A valid URL and a title are both required.")
        return redirect("siteadmin:auteur_sources_detail", pk=pk)
    _obj, created = AuteurSource.objects.get_or_create(
        collection=collection,
        url=url[:600],
        defaults={
            "title": title[:300],
            "kind": kind,
            "origin": AuteurSource.Origin.MANUAL,
            "status": AuteurSource.Status.KEPT,
        },
    )
    if not created:
        messages.info(request, "That URL is already in the list.")
    return redirect("siteadmin:auteur_sources_detail", pk=pk)


# ---------------------------------------------- Step 2: build the article ------


@staff_required
@require_POST
def auteur_article_generate(request, pk):
    collection = get_object_or_404(Collection, pk=pk, lens__slug="auteurs")
    from ai.auteur_article import start_article_generation_async

    start_article_generation_async(collection)
    return redirect("siteadmin:auteur_sources_detail", pk=pk)


@staff_required
def auteur_article_status(request, pk):
    """JSON poll for the article-generation run."""
    collection = get_object_or_404(Collection, pk=pk, lens__slug="auteurs")
    latest = _latest_orch(collection, Orchestration.Kind.AUTEUR_ARTICLE)
    if not latest:
        return JsonResponse({"terminal": True, "status": "", "error": ""})
    return JsonResponse(
        {
            "terminal": latest.status in _ORCH_TERMINAL,
            "status": latest.status,
            "error": latest.error,
        }
    )


@staff_required
@require_POST
def auteur_article_save(request, pk):
    """Persist hand-edited article HTML (AJAX; save-as-you-work)."""
    collection = get_object_or_404(Collection, pk=pk, lens__slug="auteurs")
    content = request.POST.get("content", "")
    AuteurArticle.objects.update_or_create(
        collection=collection, defaults={"content": content}
    )
    return JsonResponse({"ok": True})
