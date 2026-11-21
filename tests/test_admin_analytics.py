"""The admin's Analytics pages (siteadmin.analytics_views over analytics.queries):
Visitors, Funnel, Cohorts and the member/visitor timeline, with the bot, QA
and staff exclusions every page applies."""

from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse

from accounts.models import UserFilm
from analytics import bots, queries
from analytics.models import Event, PageView, Visitor
from tests.factories import UserFactory, UserFilmFactory

NOW = datetime(2026, 11, 25, 15, 0, tzinfo=UTC)  # a Wednesday


@pytest.fixture
def at_now(time_machine):
    time_machine.move_to(NOW, tick=False)
    return NOW


_n = iter(range(10**6))


def visitor(seen=NOW, **kw):
    return Visitor.objects.create(
        vid=f"{next(_n):032x}", first_seen_at=seen, last_seen_at=seen, **kw
    )


def view(v, path="/", at=NOW, **kw):
    return PageView.objects.create(visitor=v, at=at, path=path, status=200, **kw)


def event(v, name, at=NOW, **props):
    return Event.objects.create(visitor=v, at=at, name=name, props=props)


def get(client, name, **params):
    return client.get(reverse(f"siteadmin:{name}"), params)


@pytest.mark.django_db
class TestAccess:
    @pytest.mark.parametrize(
        "name", ["analytics_visitors", "analytics_funnel", "analytics_cohorts"]
    )
    def test_staff_only(self, client, member_client, staff_client, name, at_now):
        assert get(client, name).status_code == 302
        assert get(member_client, name).status_code == 302
        assert get(staff_client, name).status_code == 200

    def test_the_nav_lists_the_three_pages(self, staff_client, at_now):
        body = get(staff_client, "analytics_visitors").content.decode()
        for path in (
            "/admin/analytics/visitors/",
            "/admin/analytics/funnel/",
            "/admin/analytics/cohorts/",
        ):
            assert f'href="{path}"' in body
        assert ">Conversion<" not in body

    def test_the_umami_page_is_gone(self, staff_client):
        assert staff_client.get("/admin/analytics/umami/").status_code == 404


@pytest.mark.django_db
class TestVisitorsPage:
    def test_the_counts(self, staff_client, at_now):
        a = visitor(first_referrer="news.example", first_campaign="substack-dm")
        b = visitor(first_landing="/canon/")
        view(a, "/canon/")
        view(a, "/guide/")
        view(b, "/canon/")
        joined = UserFactory()
        joined.date_joined = NOW
        joined.save(update_fields=["date_joined"])
        Visitor.objects.filter(pk=a.pk).update(user=joined, linked_at=NOW)
        r = queries.visitors_report(queries.Scope())
        assert r["totals"] == {"visitors": 2, "views": 3, "new": 2, "signups": 1}
        today = r["days"][0]
        assert (today["day"], today["visitors"], today["views"]) == (NOW.date(), 2, 3)
        assert len(r["days"]) == 28
        assert {"key": "substack-dm", "visitors": 1, "signups": 1} in r["campaigns"]
        assert r["paths"][0] == {"path": "/canon/", "views": 2, "visitors": 2}
        body = get(staff_client, "analytics_visitors").content.decode()
        assert "substack-dm" in body and "data-an-days" in body

    def test_bots_qa_and_staff_are_left_out_by_default(self, at_now):
        person = visitor()
        bot = visitor(is_bot=True)
        qa = visitor(first_campaign="qa-growth/test")
        check = visitor(first_campaign="deploy-check")
        us = visitor(user=UserFactory(is_staff=True))
        for v in (person, bot, qa, check, us):
            view(v, is_bot=v.is_bot)
        assert queries.visitors_report(queries.Scope())["totals"]["visitors"] == 1
        assert (
            queries.visitors_report(queries.Scope(bots=True))["totals"]["visitors"] == 2
        )
        assert (
            queries.visitors_report(queries.Scope(us=True))["totals"]["visitors"] == 2
        )

    def test_a_bot_row_on_a_person_is_left_out(self, at_now):
        v = visitor()
        view(v)
        view(v, is_bot=True)
        assert queries.visitors_report(queries.Scope())["totals"]["views"] == 1

    def test_the_toggles_are_links(self, staff_client, at_now):
        body = get(staff_client, "analytics_visitors", range="7").content.decode()
        assert 'data-toggle="me"' in body and 'data-toggle="bots"' in body
        assert "range=7&amp;us=1" in body

    def test_each_visitor_links_to_their_page(self, staff_client, at_now):
        v = visitor()
        view(v)
        body = get(staff_client, "analytics_visitors").content.decode()
        assert reverse("siteadmin:analytics_visitor", args=[v.vid]) in body
        # The table comes straight after the totals.
        assert body.index("data-an-totals>") < body.index("data-an-visitor-table>")
        assert body.index("data-an-visitor-table>") < body.index("data-an-days>")


@pytest.mark.django_db
class TestTheVisitorTable:
    def test_visits_are_distinct_days_and_returning_means_before_the_range(
        self, at_now
    ):
        old = visitor(seen=NOW - timedelta(days=40), first_referrer="news.example")
        for days_ago in (0, 0, 3):
            view(old, at=NOW - timedelta(days=days_ago))
        view(old, at=NOW - timedelta(days=40))  # outside the 28 days
        new = visitor(first_campaign="substack-dm", first_referrer="x.example")
        view(new)
        t = queries.visitor_table(queries.Scope())
        rows = {r["visitor"].pk: r for r in t["rows"]}
        assert (rows[old.pk]["visits"], rows[old.pk]["views"]) == (2, 3)
        assert rows[old.pk]["returning"] is True
        assert rows[old.pk]["source"] == "news.example"
        assert (rows[new.pk]["visits"], rows[new.pk]["returning"]) == (1, False)
        assert rows[new.pk]["source"] == "substack-dm"  # a campaign wins
        assert queries.source_of(visitor()) == "direct"

    def test_newest_last_seen_first_and_paged(self, at_now, monkeypatch):
        monkeypatch.setattr(queries, "VISITORS_PAGE", 2)
        vs = [visitor() for _ in range(3)]
        for i, v in enumerate(vs):
            view(v, at=NOW - timedelta(hours=i))
        first = queries.visitor_table(queries.Scope())
        assert [r["visitor"].pk for r in first["rows"]] == [vs[0].pk, vs[1].pk]
        assert (first["total"], first["pages"]) == (3, 2)
        second = queries.visitor_table(queries.Scope(), page=2)
        assert [r["visitor"].pk for r in second["rows"]] == [vs[2].pk]

    def test_a_day_narrows_the_visitors_not_their_figures(self, staff_client, at_now):
        yesterday = (NOW - timedelta(days=1)).date()
        a, b = visitor(seen=NOW - timedelta(days=2)), visitor()
        view(a, at=NOW - timedelta(days=1))
        view(a, at=NOW)
        view(b)
        t = queries.visitor_table(queries.Scope(), day=yesterday)
        assert [r["visitor"].pk for r in t["rows"]] == [a.pk]
        assert t["rows"][0]["visits"] == 2
        assert t["rows"][0]["returning"] is True  # first seen before that day
        r = get(staff_client, "analytics_visitors", day=yesterday.isoformat())
        body = r.content.decode()
        assert f'data-an-visitor="{a.vid}"' in body
        assert f'data-an-visitor="{b.vid}"' not in body
        assert "all days" in body
        assert f"day={yesterday.isoformat()}" in body

    def test_a_day_outside_the_range_is_ignored(self, staff_client, at_now):
        v = visitor()
        view(v)
        body = get(
            staff_client, "analytics_visitors", day="1999-01-01"
        ).content.decode()
        assert f'data-an-visitor="{v.vid}"' in body
        assert "all days" not in body

    def test_the_marks_on_the_page(self, staff_client, at_now):
        v = visitor(seen=NOW - timedelta(days=60))
        view(v)
        view(v, at=NOW - timedelta(days=2))
        body = get(staff_client, "analytics_visitors").content.decode()
        row = body.split(f'data-an-visitor="{v.vid}"')[1].split("</tr>")[0]
        assert "data-an-returning" in row
        assert "<b>2</b>" in row


@pytest.mark.django_db
class TestFunnelPage:
    def test_steps_and_drop(self, staff_client, at_now):
        a, b, c = visitor(first_landing="/"), visitor(first_landing="/"), visitor()
        for v in (a, b, c):
            event(v, "wizard_step_shown", step="taste")
        event(a, "wizard_step_completed", step="taste")
        event(b, "wizard_step_skipped", step="taste")
        event(a, "wizard_step_shown", step="top_ten")
        event(a, "wizard_signup_click", provider="google")
        r = queries.funnel_report(queries.Scope())
        taste, top_ten = r["steps"][0], r["steps"][1]
        assert (
            taste["shown"],
            taste["completed"],
            taste["skipped"],
            taste["drop"],
        ) == (3, 1, 1, None)
        assert (top_ten["shown"], top_ten["drop"]) == (1, 67)
        assert {"provider": "google", "n": 1} in r["providers"]
        home = r["entries"][0]["stages"]
        assert [s["n"] for s in home] == [2, 2]
        assert get(staff_client, "analytics_funnel").status_code == 200

    def test_the_content_entry_funnel(self, at_now):
        member = UserFactory()
        member.date_joined = NOW
        member.save(update_fields=["date_joined"])
        v = visitor(seen=NOW - timedelta(hours=1), first_landing="/f/550/")
        view(v, "/")
        Visitor.objects.filter(pk=v.pk).update(user=member, linked_at=NOW)
        visitor(first_landing="/c/french-new-wave/")
        stages = queries.funnel_report(queries.Scope())["entries"][1]["stages"]
        assert [s["n"] for s in stages] == [2, 1, 1]


@pytest.mark.django_db
class TestCohortsPage:
    def test_a_member_active_in_week_0_and_week_2_only(self, staff_client, at_now):
        joined = NOW - timedelta(weeks=3)
        m = UserFactory()
        m.date_joined = joined
        m.save(update_fields=["date_joined"])
        for weeks in (0, 2):
            uf = UserFilmFactory(user=m)
            UserFilm.objects.filter(pk=uf.pk).update(
                log_date=joined + timedelta(weeks=weeks)
            )
        r = queries.cohorts_report(queries.Scope())
        row = next(
            x for x in r["films"] if x["week"] == queries.week_start(joined.date())
        )
        counts = [c["n"] if c else None for c in row["cells"]]
        assert counts[:4] == [1, 0, 1, 0]
        assert counts[4:] == [None] * 9  # weeks that have not happened yet
        assert row["cells"][0]["pct"] == 100
        body = get(staff_client, "analytics_cohorts").content.decode()
        assert 'data-an-grid="films"' in body and 'data-an-grid="views"' in body

    def test_staff_accounts_are_not_a_cohort(self, at_now):
        UserFactory(is_staff=True)
        assert (
            sum(r["size"] for r in queries.cohorts_report(queries.Scope())["films"])
            == 0
        )

    def test_page_views_make_the_second_grid(self, at_now):
        m = UserFactory()
        m.date_joined = NOW
        m.save(update_fields=["date_joined"])
        view(visitor(user=m), user=m)
        row = queries.cohorts_report(queries.Scope())["views"][0]
        assert row["cells"][0]["n"] == 1


@pytest.mark.django_db
class TestTimeline:
    def test_a_member_sees_their_story_newest_first(self, staff_client, at_now):
        m = UserFactory()
        v = visitor(user=m, linked_at=NOW - timedelta(minutes=5))
        view(v, "/before/", at=NOW - timedelta(minutes=10))
        event(v, "wizard_signup_click", at=NOW - timedelta(minutes=6), provider="email")
        view(v, "/after/", at=NOW, user=m)
        rows, more = queries.timeline(queries.Scope(), [v], 1)
        assert [r["kind"] for r in rows] == ["view", "event", "view"]
        assert [r["before_signup"] for r in rows] == [False, True, True]
        assert more is False
        body = staff_client.get(
            reverse("siteadmin:analytics_member", args=[m.pk])
        ).content.decode()
        assert "/before/" in body and "before sign-up" in body

    def test_rows_are_grouped_into_visits_by_day(self, staff_client, at_now):
        v = visitor()
        view(v, "/today/")
        view(v, "/earlier/", at=NOW - timedelta(days=2))
        view(v, "/earlier-too/", at=NOW - timedelta(days=2, minutes=5))
        body = staff_client.get(
            reverse("siteadmin:analytics_visitor", args=[v.vid])
        ).content.decode()
        today = NOW.date().isoformat()
        before = (NOW - timedelta(days=2)).date().isoformat()
        assert body.index(f'data-an-visit="{today}"') < body.index("/today/")
        assert body.index("/today/") < body.index(f'data-an-visit="{before}"')
        assert body.index(f'data-an-visit="{before}"') < body.index("/earlier/")
        assert "2 pages" in body

    def test_pages_of_200(self, at_now, monkeypatch):
        monkeypatch.setattr(queries, "TIMELINE_PAGE", 2)
        v = visitor()
        for i in range(5):
            view(v, f"/{i}/", at=NOW - timedelta(minutes=i))
        first, more = queries.timeline(queries.Scope(), [v], 1)
        third, last = queries.timeline(queries.Scope(), [v], 3)
        assert [r["row"].path for r in first] == ["/0/", "/1/"] and more
        assert [r["row"].path for r in third] == ["/4/"] and not last

    def test_an_unlinked_visitor_has_a_page(self, staff_client, at_now):
        v = visitor(first_campaign="newsletter")
        view(v, "/canon/")
        body = staff_client.get(
            reverse("siteadmin:analytics_visitor", args=[v.vid])
        ).content.decode()
        assert "newsletter" in body and "/canon/" in body

    def test_the_users_list_links_each_timeline(self, staff_client):
        m = UserFactory()
        body = staff_client.get(reverse("siteadmin:users_list")).content.decode()
        assert reverse("siteadmin:analytics_member", args=[m.pk]) in body


class TestProbePaths:
    @pytest.mark.parametrize(
        "path",
        [
            "/wp-login.php",
            "/wp-admin/",
            "/xmlrpc.php",
            "/index.php",
            "/.env",
            "/.git/config",
            "/phpmyadmin/",
        ],
    )
    def test_a_scanner_path_is_a_bot(self, path):
        assert bots.is_probe(path)

    @pytest.mark.parametrize("path", ["/", "/canon/", "/f/550/", "/c/wp-favourites/"])
    def test_a_real_page_is_not(self, path):
        assert not bots.is_probe(path)


@pytest.mark.django_db
class TestTheBlindSpot:
    BROWSER = {
        "HTTP_ACCEPT_LANGUAGE": "en",
        "HTTP_USER_AGENT": "Mozilla/5.0 Chrome/131",
    }

    def test_a_probe_from_a_browser_agent_is_flagged(self, client, settings):
        settings.CACHES = {
            "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
        }
        client.get("/wp-login.php", HTTP_ACCEPT="text/html", **self.BROWSER)
        assert PageView.objects.get().is_bot is True

    def test_a_script_asking_for_a_page_is_counted_as_a_bot(self, client, settings):
        settings.CACHES = {
            "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
        }
        resp = client.get("/canon/", HTTP_ACCEPT="*/*", **self.BROWSER)
        assert PageView.objects.get().is_bot is True
        assert "cb_vid" not in resp.cookies

    def test_a_pages_own_fetch_is_not(self, client, settings):
        settings.CACHES = {
            "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
        }
        client.get(
            "/canon/", HTTP_ACCEPT="*/*", HTTP_SEC_FETCH_MODE="cors", **self.BROWSER
        )
        assert not PageView.objects.exists()
