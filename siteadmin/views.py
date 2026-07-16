"""Staff-only admin console (separate from Django's built-in admin and from the
public site). Bootstrap UI, sidebar layout."""
from datetime import timedelta

from allauth.socialaccount.models import SocialAccount
from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import user_passes_test
from django.db.models import Count, ProtectedError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from catalog import tmdb
from catalog.models import Collection, CollectionFilm, Film, Lens

User = get_user_model()

# Console access is limited to staff accounts; everyone else is bounced home.
staff_required = user_passes_test(
    lambda u: u.is_active and u.is_staff, login_url="/"
)


@staff_required
def dashboard(request):
    counts = {
        "users": User.objects.count(),
        "lenses": Lens.objects.count(),
        "collections": Collection.objects.count(),
        "films": Film.objects.count(),
    }
    return render(request, "siteadmin/dashboard.html", {"counts": counts})


# ---------------------------------------------------------------- Users --------

@staff_required
def users_list(request):
    users = list(User.objects.order_by("email"))
    # provider names per user (avoids N+1)
    logins = {}
    for sa in SocialAccount.objects.all():
        logins.setdefault(sa.user_id, []).append(sa.provider)
    for u in users:
        u.logins = sorted(logins.get(u.id, []))
    return render(request, "siteadmin/users_list.html", {"users": users})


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


# --------------------------------------------------------------- Lenses --------

class LensForm(forms.ModelForm):
    class Meta:
        model = Lens
        fields = ["name", "slug", "description"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "slug": forms.TextInput(attrs={"class": "form-control"}),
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
            messages.success(request, f"{'Saved' if pk else 'Created'} lens “{saved.name}.”")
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
        fields = ["lens", "name", "slug", "description", "short_description"]
        widgets = {
            "lens": forms.Select(attrs={"class": "form-select"}),
            "name": forms.TextInput(attrs={"class": "form-control"}),
            "slug": forms.TextInput(attrs={"class": "form-control"}),
            "description": forms.Textarea(attrs={"class": "form-control", "rows": 5}),
            "short_description": forms.Textarea(attrs={"class": "form-control", "rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lens"].queryset = Lens.objects.order_by("name")
        self.fields["lens"].empty_label = "— Choose a Lens —"


@staff_required
def collections_list(request):
    collections = (
        Collection.objects.select_related("lens")
        .annotate(nfilm=Count("memberships"))
        .order_by("lens__name", "name")
    )
    return render(
        request, "siteadmin/collections_list.html", {"collections": collections}
    )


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
    return render(
        request, "siteadmin/collection_form.html", {"form": form, "obj": obj}
    )


@staff_required
@require_POST
def collection_delete(request, pk):
    obj = get_object_or_404(Collection, pk=pk)
    name = obj.name
    obj.delete()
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
    films = (
        Film.objects.annotate(
            nmemb=Count("memberships", distinct=True),
            nseen=Count("seen_by", distinct=True),
        )
        .order_by("title", "release_date")
    )
    cutoff = timezone.now() - _STALE_AFTER
    for f in films:
        f.is_stale = f.tmdb_synced_at < cutoff
    return render(request, "siteadmin/films_list.html", {"films": films})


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
        for r in raw:
            results.append({
                "tmdb_id": r.get("id"),
                "title": r.get("title") or r.get("original_title") or "",
                "year": (r.get("release_date") or "")[:4],
                "poster_url": (
                    f"https://image.tmdb.org/t/p/w92{r.get('poster_path')}"
                    if r.get("poster_path") else ""
                ),
                "in_db": r.get("id") in existing,
            })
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
    return JsonResponse({
        "film_title": film.title,
        "memberships": [
            {
                "id": m.collection_id,
                "name": m.collection.name,
                "lens": m.collection.lens.name,
                "honorable": m.is_honorable_mention,
            }
            for m in memberships
        ],
        "available": [
            {"id": c.pk, "name": c.name, "lens": c.lens.name} for c in available
        ],
    })


@staff_required
@require_POST
def film_collection_add(request, pk):
    film = get_object_or_404(Film, pk=pk)
    col = get_object_or_404(Collection, pk=request.POST.get("collection"))
    CollectionFilm.objects.get_or_create(collection=col, film=film)
    return JsonResponse({"ok": True})


@staff_required
@require_POST
def film_collection_remove(request, pk):
    film = get_object_or_404(Film, pk=pk)
    CollectionFilm.objects.filter(
        collection_id=request.POST.get("collection"), film=film
    ).delete()
    return JsonResponse({"ok": True})
