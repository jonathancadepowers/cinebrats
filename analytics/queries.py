"""The questions the admin's Analytics pages ask, in one place.

Every page reads through ``Scope``: a range of UTC days, and the two switches
every page carries. By default bots are left out (``is_bot``), QA traffic is
left out (a first campaign starting ``qa-`` or equal to ``deploy-check``), and
so is our own traffic (a visitor linked to any staff account, see
``exclude_staff``).
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.db.models import Count, F, Max, Q
from django.db.models.functions import TruncDate
from django.utils import timezone

from .models import Event, PageView, Visitor

RANGES = {"7": 7, "28": 28, "90": 90, "all": None}
DEFAULT_RANGE = "28"
QA_EXACT = ("deploy-check",)
QA_PREFIX = "qa-"
TOP_N = 10
TOP_PATHS = 20
TOP_COUNTRIES = 5
VISITORS_PAGE = 50
STEPS = ("taste", "top_ten", "letterboxd", "signup")
PROVIDERS = ("google", "apple", "email")
COHORT_WEEKS = 12


def exclude_staff(qs, visitor_field=""):
    """Drop rows from visitors linked to a staff account: that is us, on a
    network that was never excluded, before staff traffic was dropped at write
    time."""
    return qs.exclude(**{f"{visitor_field}user__is_staff": True})


def _day_start(d):
    return datetime.combine(d, time.min, tzinfo=UTC)


@dataclass
class Scope:
    range_key: str = DEFAULT_RANGE
    bots: bool = False
    us: bool = False

    @classmethod
    def from_request(cls, request):
        key = request.GET.get("range", DEFAULT_RANGE)
        return cls(
            range_key=key if key in RANGES else DEFAULT_RANGE,
            bots=request.GET.get("bots") == "1",
            us=request.GET.get("us") == "1",
        )

    @property
    def today(self):
        return timezone.now().astimezone(UTC).date()

    @property
    def since(self):
        """The first UTC day in range, or None for all time."""
        days = RANGES[self.range_key]
        return None if days is None else self.today - timedelta(days=days - 1)

    def visitors(self):
        qs = Visitor.objects.exclude(first_campaign__startswith=QA_PREFIX).exclude(
            first_campaign__in=QA_EXACT
        )
        if not self.bots:
            qs = qs.filter(is_bot=False)
        if not self.us:
            qs = exclude_staff(qs)
        return qs

    def _rows(self, model, *, ranged=True):
        qs = model.objects.filter(visitor__in=self.visitors().values("pk"))
        if not self.bots:
            qs = qs.filter(is_bot=False)
        if ranged and self.since:
            qs = qs.filter(at__gte=_day_start(self.since))
        return qs

    def page_views(self, *, ranged=True):
        return self._rows(PageView, ranged=ranged)

    def events(self, *, ranged=True):
        return self._rows(Event, ranged=ranged)

    def visitors_first_seen_in_range(self):
        qs = self.visitors()
        return (
            qs.filter(first_seen_at__gte=_day_start(self.since)) if self.since else qs
        )

    def days(self):
        """Every UTC day in range, newest first (for 'all', from the first row)."""
        start = self.since
        if start is None:
            first = self.page_views(ranged=False).order_by("at").first()
            start = first.at.astimezone(UTC).date() if first else self.today
        n = (self.today - start).days + 1
        return [self.today - timedelta(days=i) for i in range(n)]


# --------------------------------------------------------------------------- #
# Visitors                                                                     #
# --------------------------------------------------------------------------- #
def _new_signup():
    """A linked visitor whose member was created after the visitor first came:
    a sign-up from this browser, not a member returning on a new device."""
    return Q(user__isnull=False, user__date_joined__gte=F("first_seen_at"))


def _by_first_touch(scope, field):
    rows = (
        scope.visitors_first_seen_in_range()
        .values(field)
        .annotate(
            visitors=Count("pk"),
            signups=Count("user", filter=_new_signup(), distinct=True),
        )
        .order_by("-visitors", field)[:TOP_N]
    )
    return [
        {"key": r[field], "visitors": r["visitors"], "signups": r["signups"]}
        for r in rows
    ]


def visitors_report(scope):
    pv = scope.page_views()
    per_day = {
        r["day"]: r
        for r in pv.annotate(day=TruncDate("at", tzinfo=UTC))
        .values("day")
        .annotate(views=Count("pk"), visitors=Count("visitor", distinct=True))
    }
    new = Counter(
        {
            r["day"]: r["n"]
            for r in scope.visitors_first_seen_in_range()
            .annotate(day=TruncDate("first_seen_at", tzinfo=UTC))
            .values("day")
            .annotate(n=Count("pk"))
        }
    )
    signups_qs = scope.visitors().filter(user__isnull=False, linked_at__isnull=False)
    if scope.since:
        signups_qs = signups_qs.filter(linked_at__gte=_day_start(scope.since))
    signups = Counter(
        {
            r["day"]: r["n"]
            for r in signups_qs.annotate(
                day=TruncDate("linked_at", tzinfo=UTC),
                joined=TruncDate("user__date_joined", tzinfo=UTC),
            )
            .filter(day=F("joined"))
            .values("day")
            .annotate(n=Count("user", distinct=True))
        }
    )
    days = [
        {
            "day": d,
            "visitors": per_day.get(d, {}).get("visitors", 0),
            "views": per_day.get(d, {}).get("views", 0),
            "new": new.get(d, 0),
            "signups": signups.get(d, 0),
        }
        for d in scope.days()
    ]
    peak = max([r["visitors"] for r in days] + [1])
    for r in days:
        r["bar"] = round(100 * r["visitors"] / peak)
    totals = {
        "visitors": pv.values("visitor").distinct().count(),
        "views": pv.count(),
        "new": sum(new.values()),
        "signups": sum(signups.values()),
    }
    paths = list(
        pv.values("path")
        .annotate(views=Count("pk"), visitors=Count("visitor", distinct=True))
        .order_by("-views", "path")[:TOP_PATHS]
    )
    countries = list(
        pv.exclude(country="")
        .values("country")
        .annotate(n=Count("visitor", distinct=True))
        .order_by("-n", "country")[:TOP_COUNTRIES]
    )
    return {
        "days": days,
        "totals": totals,
        "referrers": _by_first_touch(scope, "first_referrer"),
        "campaigns": _by_first_touch(scope, "first_campaign"),
        "landings": _by_first_touch(scope, "first_landing"),
        "paths": paths,
        "countries": countries,
    }


def source_of(visitor):
    """Where a visitor came from, in one word: the campaign when there is one,
    else the referring site, else "direct"."""
    return visitor.first_campaign or visitor.first_referrer or "direct"


def visitor_table(scope, *, day=None, page=1):
    """One row per visitor with a page view in range, newest last-seen first,
    ``VISITORS_PAGE`` to a page. With ``day`` (a UTC date), only visitors with a
    page view that day; their figures still cover the whole range.

    ``visits`` counts the distinct UTC days with a page view; ``returning``
    marks a visitor first seen before the range began (before ``day``, when
    one is chosen), so it reads "had been here before"."""
    pv = scope.page_views()
    if day is not None:
        start = _day_start(day)
        on_day = pv.filter(at__gte=start, at__lt=start + timedelta(days=1))
        pv = pv.filter(visitor__in=on_day.values("visitor"))
    agg = (
        pv.values("visitor")
        .annotate(
            views=Count("pk"),
            visits=Count(TruncDate("at", tzinfo=UTC), distinct=True),
            last=Max("at"),
        )
        .order_by("-last", "-visitor")
    )
    total = agg.count()
    page = max(1, page)
    chunk = list(agg[(page - 1) * VISITORS_PAGE : page * VISITORS_PAGE])
    by_pk = Visitor.objects.select_related("user").in_bulk(
        [r["visitor"] for r in chunk]
    )
    if day is not None:
        cutoff = _day_start(day)
    elif scope.since:
        cutoff = _day_start(scope.since)
    else:
        cutoff = None
    rows = []
    for r in chunk:
        v = by_pk[r["visitor"]]
        rows.append(
            {
                "visitor": v,
                "views": r["views"],
                "visits": r["visits"],
                "last": r["last"],
                "source": source_of(v),
                "returning": cutoff is not None and v.first_seen_at < cutoff,
            }
        )
    pages = max(1, -(-total // VISITORS_PAGE))
    return {"rows": rows, "total": total, "page": min(page, pages), "pages": pages}


# --------------------------------------------------------------------------- #
# Funnel                                                                       #
# --------------------------------------------------------------------------- #
def _distinct_visitors(qs):
    return set(qs.values_list("visitor_id", flat=True).distinct())


def _pct(part, whole):
    return round(100 * part / whole) if whole else None


def funnel_report(scope):
    ev = scope.events()
    steps = []
    prev = None
    for step in STEPS:
        mine = ev.filter(props__step=step)
        shown = len(_distinct_visitors(mine.filter(name="wizard_step_shown")))
        completed = len(_distinct_visitors(mine.filter(name="wizard_step_completed")))
        skipped = len(_distinct_visitors(mine.filter(name="wizard_step_skipped")))
        drop = None
        if prev:
            drop = 100 - _pct(shown, prev)
        steps.append(
            {
                "step": step,
                "shown": shown,
                "completed": completed,
                "skipped": skipped,
                "drop": drop,
            }
        )
        prev = shown
    clicks = ev.filter(name="wizard_signup_click")
    providers = [
        {"provider": p, "n": len(_distinct_visitors(clicks.filter(props__provider=p)))}
        for p in PROVIDERS
    ]
    in_wizard = _distinct_visitors(ev.filter(name="wizard_step_shown"))
    signed_up = (
        scope.visitors()
        .filter(pk__in=in_wizard)
        .filter(_new_signup())
        .values("user")
        .distinct()
        .count()
    )

    fresh = scope.visitors_first_seen_in_range()
    landed_home = set(fresh.filter(first_landing="/").values_list("pk", flat=True))
    reached_taste = landed_home & _distinct_visitors(
        scope.events(ranged=False).filter(name="wizard_step_shown", props__step="taste")
    )
    content = set(
        fresh.filter(
            Q(first_landing__startswith="/f/")
            | Q(first_landing__startswith="/c/")
            | Q(first_landing="/canon/")
        ).values_list("pk", flat=True)
    )
    reached_home = content & _distinct_visitors(
        scope.page_views(ranged=False).filter(path="/")
    )
    content_signed = (
        scope.visitors().filter(pk__in=reached_home).filter(_new_signup()).count()
    )
    entries = [
        {
            "label": "Landed on the homepage",
            "stages": [
                ("landed on /", len(landed_home)),
                ("reached the taste step", len(reached_taste)),
            ],
        },
        {
            "label": "Landed on a film, collection or the canon",
            "stages": [
                ("landed on /f/, /c/ or /canon/", len(content)),
                ("reached /", len(reached_home)),
                ("signed up", content_signed),
            ],
        },
    ]
    for entry in entries:
        first = entry["stages"][0][1]
        entry["stages"] = [
            {"label": label, "n": n, "pct": _pct(n, first)}
            for label, n in entry["stages"]
        ]
    return {
        "steps": steps,
        "providers": providers,
        "signed_up": signed_up,
        "entries": entries,
    }


# --------------------------------------------------------------------------- #
# Cohorts                                                                      #
# --------------------------------------------------------------------------- #
def week_start(d):
    """The Monday of a UTC date's week."""
    return d - timedelta(days=d.weekday())


def _grid(members, activity, today):
    """Rows of sign-up weeks; cell k = members active in week k after joining."""
    cohorts = defaultdict(list)
    for uid, joined in members.items():
        cohorts[week_start(joined)].append(uid)
    if not cohorts:
        return []
    this_week = week_start(today)
    rows = []
    wk = min(cohorts)
    while wk <= this_week:
        uids = cohorts.get(wk, [])
        cells = []
        for k in range(COHORT_WEEKS + 1):
            target = wk + timedelta(weeks=k)
            if target > this_week:
                cells.append(None)
                continue
            n = sum(1 for u in uids if target in activity.get(u, ()))
            pct = _pct(n, len(uids)) or 0
            cells.append({"n": n, "pct": pct, "alpha": f"{0.85 * pct / 100:.2f}"})
        rows.append({"week": wk, "size": len(uids), "cells": cells})
        wk += timedelta(weeks=1)
    return list(reversed(rows))


def cohorts_report(scope):
    from accounts.models import UserFilm

    users = get_user_model().objects.all()
    if not scope.us:
        users = users.filter(is_staff=False)
    members = {
        uid: joined.astimezone(UTC).date()
        for uid, joined in users.values_list("pk", "date_joined")
    }
    films = defaultdict(set)
    for uid, logged in UserFilm.objects.filter(user_id__in=members).values_list(
        "user_id", "log_date"
    ):
        films[uid].add(week_start(logged.astimezone(UTC).date()))
    views = defaultdict(set)
    pv = scope.page_views(ranged=False).filter(user_id__in=members)
    for uid, day in (
        pv.annotate(day=TruncDate("at", tzinfo=UTC))
        .values_list("user_id", "day")
        .distinct()
    ):
        views[uid].add(week_start(day))
    return {
        "weeks": list(range(COHORT_WEEKS + 1)),
        "films": _grid(members, films, scope.today),
        "views": _grid(members, views, scope.today),
    }


# --------------------------------------------------------------------------- #
# One member, or one visitor                                                   #
# --------------------------------------------------------------------------- #
TIMELINE_PAGE = 200


def timeline(scope, visitors, page):
    """Page views and events of these visitors, interleaved, newest first."""
    vids = [v.pk for v in visitors]
    take = TIMELINE_PAGE * page + 1
    pv = PageView.objects.filter(visitor_id__in=vids)
    ev = Event.objects.filter(visitor_id__in=vids)
    if not scope.bots:
        pv, ev = pv.filter(is_bot=False), ev.filter(is_bot=False)
    rows = [
        {"kind": "view", "at": r.at, "row": r, "visitor_id": r.visitor_id}
        for r in pv.order_by("-at", "-pk")[:take]
    ] + [
        {"kind": "event", "at": r.at, "row": r, "visitor_id": r.visitor_id}
        for r in ev.order_by("-at", "-pk")[:take]
    ]
    rows.sort(key=lambda r: r["at"], reverse=True)
    linked = {v.pk: v.linked_at for v in visitors}
    for r in rows:
        when = linked.get(r["visitor_id"])
        r["before_signup"] = when is not None and r["at"] < when
    start = TIMELINE_PAGE * (page - 1)
    return rows[start : start + TIMELINE_PAGE], len(rows) > start + TIMELINE_PAGE
