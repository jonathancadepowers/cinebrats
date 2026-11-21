"""The Analytics section of /admin: Visitors, Funnel, Cohorts, and one member's
or one visitor's timeline. Read-only views over the analytics app's tables;
every query goes through ``analytics.queries.Scope``."""

from datetime import UTC, date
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


def _scope_params(scope, **extra):
    params = {
        "range": scope.range_key,
        "bots": "1" if scope.bots else "",
        "us": "1" if scope.us else "",
        **extra,
    }
    return "?" + urlencode({k: v for k, v in params.items() if v})


def _day(request, scope):
    """The ``day`` filter, when it names a UTC day inside the range."""
    try:
        d = date.fromisoformat(request.GET.get("day", ""))
    except ValueError:
        return None
    return d if d in set(scope.days()) else None


@staff_required
def analytics_visitors(request):
    scope = queries.Scope.from_request(request)
    report = queries.visitors_report(scope)
    day = _day(request, scope)
    table = queries.visitor_table(scope, day=day, page=_page_number(request))
    on = day.isoformat() if day else ""
    for d in report["days"]:
        d["url"] = _scope_params(scope, day=d["day"].isoformat())
        d["on"] = d["day"] == day
    table["prev_url"] = (
        _scope_params(scope, day=on, page=table["page"] - 1)
        if table["page"] > 1
        else ""
    )
    table["next_url"] = (
        _scope_params(scope, day=on, page=table["page"] + 1)
        if table["page"] < table["pages"]
        else ""
    )
    return _page(
        request,
        "siteadmin/analytics/visitors.html",
        "visitors",
        {
            **report,
            "table": table,
            "day": day,
            "clear_day_url": _scope_params(scope),
        },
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
    # One visit per UTC day, so "what did they do" reads as sessions.
    visits = []
    for r in rows:
        d = r["at"].astimezone(UTC).date()
        if not visits or visits[-1]["day"] != d:
            visits.append({"day": d, "rows": [], "views": 0})
        visits[-1]["rows"].append(r)
        visits[-1]["views"] += r["kind"] == "view"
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
            "visits": visits,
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
