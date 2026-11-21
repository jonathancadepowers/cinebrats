"""The Analytics section of /admin: Visitors, Funnel, Cohorts, and one member's
or one visitor's timeline. Read-only views over the analytics app's tables;
every query goes through ``analytics.queries.Scope``."""

from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.shortcuts import get_object_or_404, render

from analytics import queries
from analytics.models import Visitor

from .views import staff_required


def _controls(scope):
    """The range picker and the two switches, as links that keep the rest of
    the query string."""

    def link(**change):
        params = {
            "range": scope.range_key,
            "bots": "1" if scope.bots else "",
            "us": "1" if scope.us else "",
        }
        params.update(change)
        return "?" + urlencode({k: v for k, v in params.items() if v})

    return {
        "scope": scope,
        "ranges": [
            {
                "key": k,
                "label": "All" if k == "all" else f"{k} days",
                "url": link(range=k),
                "on": k == scope.range_key,
            }
            for k in queries.RANGES
        ],
        "bots_url": link(bots="" if scope.bots else "1"),
        "us_url": link(us="" if scope.us else "1"),
    }


def _page(request, template, nav, data, scope):
    return render(request, template, {**_controls(scope), **data, "nav": nav})


@staff_required
def analytics_visitors(request):
    scope = queries.Scope.from_request(request)
    return _page(
        request,
        "siteadmin/analytics/visitors.html",
        "visitors",
        queries.visitors_report(scope),
        scope,
    )


@staff_required
def analytics_funnel(request):
    scope = queries.Scope.from_request(request)
    return _page(
        request,
        "siteadmin/analytics/funnel.html",
        "funnel",
        queries.funnel_report(scope),
        scope,
    )


@staff_required
def analytics_cohorts(request):
    scope = queries.Scope.from_request(request)
    report = queries.cohorts_report(scope)
    grids = [
        {"key": "films", "title": "Logged a film that week", "rows": report["films"]},
        {
            "key": "views",
            "title": "Visited the site that week",
            "rows": report["views"],
        },
    ]
    return _page(
        request,
        "siteadmin/analytics/cohorts.html",
        "cohorts",
        {"weeks": report["weeks"], "grids": grids},
        scope,
    )


def _page_number(request):
    try:
        return max(1, int(request.GET.get("page", 1)))
    except ValueError:
        return 1


def _page_url(scope, page):
    params = {"page": page}
    if scope.bots:
        params["bots"] = "1"
    return "?" + urlencode(params)


def _timeline_page(request, *, member, visitors, title):
    scope = queries.Scope.from_request(request)
    page = _page_number(request)
    rows, more = queries.timeline(scope, visitors, page)
    return render(
        request,
        "siteadmin/analytics/timeline.html",
        {
            **_controls(scope),
            "nav": "timeline",
            "member": member,
            "visitors": visitors,
            "title": title,
            "rows": rows,
            "page": page,
            "prev_url": _page_url(scope, page - 1) if page > 1 else "",
            "next_url": _page_url(scope, page + 1) if more else "",
        },
    )


@staff_required
def analytics_member(request, pk):
    member = get_object_or_404(get_user_model(), pk=pk)
    visitors = list(Visitor.objects.filter(user=member).order_by("first_seen_at"))
    return _timeline_page(
        request, member=member, visitors=visitors, title=member.profile_slug or f"#{pk}"
    )


@staff_required
def analytics_visitor(request, vid):
    visitor = get_object_or_404(Visitor, vid=vid)
    if visitor.user_id:
        member = visitor.user
        visitors = list(Visitor.objects.filter(user=member).order_by("first_seen_at"))
        return _timeline_page(
            request, member=member, visitors=visitors, title=member.profile_slug
        )
    return _timeline_page(
        request, member=None, visitors=[visitor], title=f"Visitor {vid[:8]}"
    )
