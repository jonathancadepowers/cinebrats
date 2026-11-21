"""The site's own analytics (the analytics app): the cb_vid cookie, server-side
page views, the event endpoint, bot flags, linking a sign-up to its visitor,
and pruning."""

import json
import re
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.management import call_command
from django.test import Client, RequestFactory
from django.urls import reverse
from django.utils import timezone

from analytics import bots, recording
from analytics.models import Event, PageView, Visitor
from ops.models import Log
from tests.factories import UserFactory

CHROME = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148"
BROWSER = {
    "HTTP_ACCEPT": "text/html,application/xhtml+xml",
    "HTTP_ACCEPT_LANGUAGE": "en-GB,en;q=0.9",
    "HTTP_USER_AGENT": CHROME,
}
VERIFY_RE = re.compile(r"/accounts/email/verify/[^\s\"<]+")


@pytest.fixture(autouse=True)
def _own_cache(settings):
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    }
    settings.ANALYTICS_ENABLED = True
    from django.core.cache import cache

    cache.clear()  # the counters behind the bot rules must not carry between tests


def _vid(client):
    return client.cookies[recording.COOKIE].value


def _event(client, body, **extra):
    raw = body if isinstance(body, (str, bytes)) else json.dumps(body)
    return client.post(
        reverse("analytics_event"), data=raw, content_type="text/plain", **extra
    )


# --------------------------------------------------------------------------- #
# The cookie                                                                   #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestTheCookie:
    def test_the_first_page_sets_a_random_id(self, client):
        resp = client.get("/canon/", **BROWSER)
        c = resp.cookies[recording.COOKIE]
        assert re.fullmatch(r"[0-9a-f]{32}", c.value)
        assert c["httponly"] is True
        assert c["samesite"] == "Lax"
        assert c["max-age"] == recording.MAX_AGE

    def test_it_is_never_rotated(self, client):
        client.get("/canon/", **BROWSER)
        first = _vid(client)
        resp = client.get("/guide/", **BROWSER)
        assert recording.COOKIE not in resp.cookies
        assert _vid(client) == first
        assert Visitor.objects.count() == 1

    def test_a_member_gets_one_too(self, client):
        client.force_login(UserFactory())
        resp = client.get("/canon/", **BROWSER)
        assert recording.COOKIE in resp.cookies

    @pytest.mark.parametrize(
        "path",
        [
            "/static/x.css",
            "/robots.txt",
            "/sitemap.xml",
            "/stats/members.json",
            "/admin/",
        ],
    )
    def test_never_on_machine_or_staff_paths(self, client, path):
        resp = client.get(path, **BROWSER)
        assert recording.COOKIE not in resp.cookies

    def test_never_on_a_non_html_request(self, client):
        # A page's own fetch (the browser sends Sec-Fetch-Mode) is not a view;
        # a script asking for a page is counted as a bot, with no cookie.
        resp = client.get(
            "/canon/", HTTP_ACCEPT="application/json", HTTP_SEC_FETCH_MODE="cors"
        )
        assert recording.COOKIE not in resp.cookies
        assert not PageView.objects.exists()

    def test_nothing_is_recorded_when_switched_off(self, client, settings):
        settings.ANALYTICS_ENABLED = False
        client.get("/canon/", **BROWSER)
        assert not Visitor.objects.exists()


# --------------------------------------------------------------------------- #
# Page views and first touch                                                   #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestPageViews:
    def test_an_anonymous_view_is_recorded_whole(self, client):
        client.get(
            "/canon/?ref=Substack-DM&utm_medium=email&q=x",
            HTTP_REFERER="https://someone.substack.com/p/a-post",
            HTTP_CF_IPCOUNTRY="gb",
            **{**BROWSER, "HTTP_USER_AGENT": PHONE},
        )
        pv = PageView.objects.get()
        assert pv.path == "/canon/"
        assert pv.query_keys == ["q", "ref", "utm_medium"]
        assert pv.campaign == "substack-dm/email"
        assert pv.referrer_host == "someone.substack.com"
        assert (pv.device, pv.country, pv.status, pv.user_id) == (
            "handheld",
            "GB",
            200,
            None,
        )
        assert pv.is_bot is False
        v = pv.visitor
        assert (v.first_referrer, v.first_landing, v.first_campaign) == (
            "someone.substack.com",
            "/canon/",
            "substack-dm/email",
        )
        assert (v.first_device, v.first_country) == ("handheld", "GB")
        assert len(v.network_hash) == 64

    def test_first_touch_is_written_once(self, client):
        client.get("/canon/?ref=first", HTTP_REFERER="https://a.example/", **BROWSER)
        client.get("/guide/?ref=second", HTTP_REFERER="https://b.example/", **BROWSER)
        v = Visitor.objects.get()
        assert (v.first_campaign, v.first_referrer, v.first_landing) == (
            "first",
            "a.example",
            "/canon/",
        )
        assert PageView.objects.count() == 2
        assert v.last_seen_at >= v.first_seen_at

    def test_a_member_view_carries_the_member(self, client):
        member = UserFactory()
        client.force_login(member)
        client.get("/canon/", **BROWSER)
        assert PageView.objects.get().user_id == member.pk

    def test_a_missing_page_is_recorded_as_404(self, client):
        client.get("/c/no-such-collection/", **BROWSER)
        assert PageView.objects.get().status == 404

    def test_a_redirect_is_not_a_page_view(self, client):
        client.get("/profile/", **BROWSER)
        assert not PageView.objects.exists()

    def test_query_values_never_land(self, client):
        client.get("/canon/?email=someone%40example.com&ref=x", **BROWSER)
        pv = PageView.objects.get()
        stored = json.dumps(
            [
                pv.path,
                pv.query_keys,
                pv.campaign,
                pv.referrer_host,
                pv.visitor.first_landing,
                pv.visitor.first_campaign,
            ]
        )
        assert "someone" not in stored and "example.com" not in stored
        assert pv.query_keys == ["email", "ref"]

    def test_a_visit_from_our_own_site_has_no_referrer(self, client):
        client.get("/canon/", HTTP_REFERER="https://cinebrats.com/guide/", **BROWSER)
        assert PageView.objects.get().referrer_host == ""

    def test_campaign_values_are_reduced_and_capped(self):
        c = recording.campaign_from({"ref": "<script>" + "a" * 200})
        assert re.fullmatch(r"[a-z0-9._/-]*", c) and len(c) <= 40
        assert (
            recording.campaign_from(
                {"utm_source": "News", "utm_medium": "Email", "utm_campaign": "Nov"}
            )
            == "news/email/nov"
        )
        assert recording.campaign_from({}) == ""

    def test_a_sign_in_link_never_lands_in_a_path(self, client):
        client.get("/accounts/email/verify/SECRETTOKEN123/", **BROWSER)
        paths = list(PageView.objects.values_list("path", flat=True))
        paths += list(Visitor.objects.values_list("first_landing", flat=True))
        assert paths and all("SECRETTOKEN123" not in p for p in paths)
        assert "/accounts/email/verify/*/" in paths

    def test_a_confirmation_key_is_redacted_too(self):
        assert "abc123" not in recording.safe_path("/accounts/confirm-email/abc123/")


# --------------------------------------------------------------------------- #
# Bots                                                                         #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestBots:
    def test_the_sign_in_email_bot_is_caught(self, client):
        # The bot that mailed links to strangers: Chrome/124, no Accept-Language.
        client.get(
            "/",
            HTTP_ACCEPT="text/html",
            HTTP_USER_AGENT=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
        )
        assert PageView.objects.get().is_bot is True
        assert Visitor.objects.get().is_bot is True

    @pytest.mark.parametrize(
        "ua",
        [
            "Googlebot/2.1",
            "python-requests/2.32",
            "curl/8.4.0",
            "HeadlessChrome/120",
            "",
        ],
    )
    def test_a_known_bot_agent_is_flagged(self, ua):
        assert bots.ua_is_bot(ua)

    def test_a_person_is_not(self, client):
        client.get("/canon/", **BROWSER)
        assert PageView.objects.get().is_bot is False

    def test_a_flood_from_one_network_is_flagged(self, client, monkeypatch):
        monkeypatch.setattr(bots, "MAX_VIEWS_PER_NETWORK_PER_HOUR", 3)
        for _ in range(4):
            client.get("/canon/", HTTP_CF_CONNECTING_IP="2.26.150.9", **BROWSER)
        flags = list(
            PageView.objects.order_by("at", "pk").values_list("is_bot", flat=True)
        )
        assert flags == [False, False, False, True]

    def test_a_monitor_checking_one_page_is_flagged_with_its_earlier_hits(
        self, time_machine
    ):
        time_machine.move_to(datetime(2026, 11, 21, 12, 0, tzinfo=UTC), tick=False)
        for _ in range(4):
            Client().get("/", HTTP_CF_CONNECTING_IP="5.6.7.8", **BROWSER)
            time_machine.shift(timedelta(minutes=20))
        assert Visitor.objects.count() == 4
        assert set(Visitor.objects.values_list("is_bot", flat=True)) == {True}
        assert set(PageView.objects.values_list("is_bot", flat=True)) == {True}

    def test_a_person_who_read_on_is_not_swept_up(self, time_machine):
        time_machine.move_to(datetime(2026, 11, 21, 12, 0, tzinfo=UTC), tick=False)
        reader = Client()
        reader.get("/", HTTP_CF_CONNECTING_IP="5.6.7.8", **BROWSER)
        reader.get("/canon/", HTTP_CF_CONNECTING_IP="5.6.7.8", **BROWSER)
        for _ in range(3):
            time_machine.shift(timedelta(minutes=20))
            Client().get("/", HTTP_CF_CONNECTING_IP="5.6.7.8", **BROWSER)
        person = Visitor.objects.get(vid=reader.cookies["cb_vid"].value)
        assert person.is_bot is False
        assert Visitor.objects.filter(is_bot=True).count() == 3

    def test_spread_out_or_different_pages_is_not_a_pattern(self, time_machine):
        time_machine.move_to(datetime(2026, 11, 21, 12, 0, tzinfo=UTC), tick=False)
        for _ in range(4):
            Client().get("/", HTTP_CF_CONNECTING_IP="5.6.7.8", **BROWSER)
            time_machine.shift(timedelta(hours=1, minutes=5))
        for path in ("/canon/", "/guide/", "/welcome/"):
            Client().get(path, HTTP_CF_CONNECTING_IP="9.9.9.9", **BROWSER)
        Client().get("/", HTTP_CF_CONNECTING_IP="9.9.9.9", **BROWSER)
        assert not Visitor.objects.filter(is_bot=True).exists()

    def test_bot_rows_are_still_written(self, client):
        client.get("/canon/", HTTP_ACCEPT="text/html", HTTP_USER_AGENT="curl/8.4.0")
        assert PageView.objects.filter(is_bot=True).count() == 1


# --------------------------------------------------------------------------- #
# Events                                                                       #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestEvents:
    def _visit(self, client):
        client.get("/canon/", **BROWSER)

    def test_a_valid_event_is_written(self, client):
        self._visit(client)
        resp = _event(
            client,
            {"n": "wizard_step_shown", "p": {"step": "taste"}, "u": "/?x=y"},
            HTTP_USER_AGENT=CHROME,
            HTTP_ACCEPT_LANGUAGE="en",
        )
        assert resp.status_code == 204
        ev = Event.objects.get()
        assert (ev.name, ev.props, ev.path, ev.is_bot) == (
            "wizard_step_shown",
            {"step": "taste"},
            "/",
            False,
        )
        assert ev.visitor.vid == _vid(client)

    def test_a_member_event_carries_the_member(self, client):
        member = UserFactory()
        client.force_login(member)
        self._visit(client)
        _event(client, {"n": "film_rated"})
        assert Event.objects.get().user_id == member.pk

    @pytest.mark.parametrize("name", ["Bad Name", "x" * 61, "", None, "drop;table"])
    def test_a_bad_name_is_refused(self, client, name):
        self._visit(client)
        assert _event(client, {"n": name}).status_code == 400
        assert not Event.objects.exists()

    def test_no_cookie_writes_nothing(self, client):
        assert _event(client, {"n": "film_rated"}).status_code == 204
        assert not Event.objects.exists()

    def test_props_over_two_kilobytes_are_refused(self, client):
        self._visit(client)
        resp = _event(client, {"n": "x", "p": {"k": "a" * 2100}})
        assert resp.status_code == 400

    @pytest.mark.parametrize("props", [{"k": {"nested": 1}}, {"k": [1]}, ["list"]])
    def test_props_must_be_flat(self, client, props):
        self._visit(client)
        assert _event(client, {"n": "x", "p": props}).status_code == 400

    def test_the_rate_limit(self, client):
        self._visit(client)
        for _ in range(65):
            _event(client, {"n": "spam"})
        assert Event.objects.count() == 60

    def test_another_site_cannot_post(self, client):
        self._visit(client)
        _event(client, {"n": "x"}, HTTP_ORIGIN="https://evil.example")
        assert not Event.objects.exists()

    def test_the_script_posts_to_the_endpoint(self, client):
        body = client.get("/canon/", **BROWSER).content.decode()
        assert "'/a/e/'" in body
        assert "data-cb-event" in body


# --------------------------------------------------------------------------- #
# Linking a sign-up to its visitor                                             #
# --------------------------------------------------------------------------- #
def _request_link(client, email):
    client.post(
        reverse("magic_link_request"),
        data=json.dumps({"email": email}),
        content_type="application/json",
    )


@pytest.mark.django_db
class TestLinking:
    def test_the_email_link_links_the_browser_it_was_opened_in(
        self, client, mailoutbox
    ):
        client.get("/canon/?ref=newsletter", **BROWSER)
        vid = _vid(client)
        _request_link(client, "new@example.com")
        link = VERIFY_RE.search(mailoutbox[-1].body).group(0)
        client.post(link, **BROWSER)
        user = get_user_model().objects.get(email="new@example.com")
        v = Visitor.objects.get(vid=vid)
        assert v.user_id == user.pk and v.linked_at is not None
        assert v.first_campaign == "newsletter"

    def test_a_link_opened_in_another_browser_links_that_browser(
        self, client, mailoutbox
    ):
        client.get("/canon/?ref=first-browser", **BROWSER)
        first = _vid(client)
        _request_link(client, "new@example.com")
        link = VERIFY_RE.search(mailoutbox[-1].body).group(0)
        client.cookies.clear()
        client.get(link, **BROWSER)  # the confirm page, in the new browser
        second = _vid(client)
        client.post(link, **BROWSER)
        user = get_user_model().objects.get(email="new@example.com")
        assert Visitor.objects.get(vid=second).user_id == user.pk
        assert Visitor.objects.get(vid=first).user_id is None

    def test_a_social_sign_up_links_its_visitor(self, client):
        from allauth.account.models import EmailAddress
        from allauth.core.context import request_context
        from allauth.socialaccount.internal.flows.signup import process_signup
        from allauth.socialaccount.models import SocialAccount, SocialLogin

        client.get("/guide/?utm_source=letterboxd", **BROWSER)
        vid = _vid(client)
        request = RequestFactory().get("/accounts/google/login/callback/")
        request.COOKIES[recording.COOKIE] = vid
        SessionMiddleware(lambda r: None).process_request(request)
        MessageMiddleware(lambda r: None).process_request(request)
        request.user = AnonymousUser()
        User = get_user_model()
        sociallogin = SocialLogin(
            user=User(email="social@example.com"),
            account=SocialAccount(provider="google", uid="123"),
            email_addresses=[
                EmailAddress(email="social@example.com", verified=True, primary=True)
            ],
        )
        with request_context(request):
            process_signup(request, sociallogin)
        user = User.objects.get(email="social@example.com")
        v = Visitor.objects.get(vid=vid)
        assert v.user_id == user.pk
        assert v.first_campaign == "letterboxd"

    def test_a_second_device_links_on_its_first_signed_in_view(self, client):
        member = UserFactory()
        client.get("/canon/", **BROWSER)
        client.force_login(member)
        client.get("/guide/", **BROWSER)
        assert Visitor.objects.get().user_id == member.pk

    def test_it_never_relinks(self, client):
        first, second = UserFactory(), UserFactory()
        client.force_login(first)
        client.get("/canon/", **BROWSER)
        client.force_login(second)
        client.get("/guide/", **BROWSER)
        v = Visitor.objects.get()
        assert v.user_id == first.pk
        assert PageView.objects.order_by("at", "pk").last().user_id == second.pk


# --------------------------------------------------------------------------- #
# Pruning                                                                      #
# --------------------------------------------------------------------------- #
def _visitor(vid, seen, user=None):
    return Visitor.objects.create(
        vid=vid, first_seen_at=seen, last_seen_at=seen, user=user
    )


@pytest.mark.django_db
class TestPrune:
    def test_old_rows_go_and_linked_visitors_stay(self):
        old = timezone.now() - timedelta(days=401)
        new = timezone.now() - timedelta(days=10)
        member = UserFactory()
        stale = _visitor("a" * 32, old)
        linked = _visitor("b" * 32, old, user=member)
        fresh = _visitor("c" * 32, new)
        PageView.objects.create(visitor=stale, at=old, path="/", status=200)
        PageView.objects.create(visitor=fresh, at=new, path="/", status=200)
        Event.objects.create(visitor=linked, at=old, name="x")

        call_command("prune_analytics")

        assert set(Visitor.objects.values_list("vid", flat=True)) == {
            "b" * 32,
            "c" * 32,
        }
        assert PageView.objects.count() == 1
        assert not Event.objects.exists()
        assert Log.objects.filter(source="prune_analytics").count() == 1

    def test_it_is_idempotent(self):
        _visitor("a" * 32, timezone.now() - timedelta(days=500))
        call_command("prune_analytics")
        call_command("prune_analytics")
        assert not Visitor.objects.exists()
        assert Log.objects.filter(source="prune_analytics").count() == 2

    def test_the_jobs_page_lists_it(self):
        from siteadmin.views import _discover_jobs

        assert "prune_analytics" in {j["name"] for j in _discover_jobs()}


# --------------------------------------------------------------------------- #
# The wizard's events                                                          #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestTheWizardReportsItsSteps:
    def test_the_wizard_carries_its_step_events(self, client):
        body = client.get("/", **BROWSER).content.decode()
        for name in (
            "wizard_step_shown",
            "wizard_step_completed",
            "wizard_step_skipped",
            "wizard_signup_click",
        ):
            assert name in body
        for provider in ("google", "apple", "email"):
            assert f'data-ob-provider="{provider}"' in body


# --------------------------------------------------------------------------- #
# The privacy entry                                                            #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestThePrivacyEntry:
    def test_it_names_our_own_cookie_and_not_umami(self):
        from ops.models import Faq

        answer = Faq.objects.get(
            slug="what-data-does-cinebrats-collect-and-how-is-it-han"
        ).answer
        assert "one cookie of our own that holds a random number" in answer
        assert "A third holds the random number we count visits by" in answer
        assert "umami" not in answer.lower()
        assert "*Last updated: November 2026.*" in answer

    def test_each_edit_starts_from_the_shipped_text(self):
        import importlib

        old = importlib.import_module(
            "ops.migrations.0081_faq_refresh_import_privacy_dates"
        ).PRIVACY_ANSWER
        edits = importlib.import_module(
            "ops.migrations.0082_faq_privacy_own_analytics"
        ).EDITS
        for before, _after in edits:
            assert before in old


@pytest.mark.django_db
class TestUmamiIsRetired:
    def test_the_old_alerts_and_settings_are_purged(self):
        import importlib

        from ops.models import InfraNotification, Setting

        mig = importlib.import_module("ops.migrations.0083_retire_umami")
        InfraNotification.objects.create(
            title="t", message="m", source="notify_new_visitors"
        )
        InfraNotification.objects.create(title="t", message="m", source="oauth")
        Setting.objects.create(key="visitor_notify_after", value="x")

        from django.apps import apps

        mig.forward(apps, None)
        assert list(InfraNotification.objects.values_list("source", flat=True)) == [
            "oauth"
        ]
        assert not Setting.objects.filter(key="visitor_notify_after").exists()

    def test_each_privacy_edit_starts_from_the_0082_text(self):
        import importlib

        m81 = importlib.import_module(
            "ops.migrations.0081_faq_refresh_import_privacy_dates"
        )
        m82 = importlib.import_module("ops.migrations.0082_faq_privacy_own_analytics")
        m83 = importlib.import_module("ops.migrations.0083_retire_umami")
        text = m83._apply(m82._apply(m81.PRIVACY_ANSWER, m82.EDITS), m83.EDITS)
        assert "umami" not in text.lower()

    def test_the_job_is_gone(self):
        from django.core.management import get_commands

        assert "notify_new_visitors" not in get_commands()


@pytest.mark.django_db
class TestStoredPeriodicRowsAreFlagged:
    """analytics/0004 applies the periodic-checker rule to rows stored before it."""

    def run(self):
        from importlib import import_module

        from django.apps import apps

        import_module(
            "analytics.migrations.0004_flag_stored_periodic_visitors"
        ).forward(apps, None)

    def make(self, net, landing, at, views=1):
        v = Visitor.objects.create(
            vid=f"{abs(hash((net, landing, at))):032x}"[:32],
            first_seen_at=at,
            last_seen_at=at,
            first_landing=landing,
            network_hash=net,
        )
        for i in range(views):
            PageView.objects.create(
                visitor=v, at=at + timedelta(minutes=i), path=landing, status=200
            )
        return v

    def test_a_monitor_every_twenty_minutes_is_flagged(self):
        t0 = datetime(2026, 11, 21, 3, 0, tzinfo=UTC)
        hits = [
            self.make("dutch", "/", t0 + timedelta(minutes=20 * i)) for i in range(8)
        ]
        reader = self.make("dutch", "/", t0 + timedelta(minutes=5), views=2)
        lone = self.make("swede", "/", t0)
        self.run()
        assert all(Visitor.objects.get(pk=v.pk).is_bot for v in hits)
        assert not Visitor.objects.get(pk=reader.pk).is_bot
        assert not Visitor.objects.get(pk=lone.pk).is_bot
        assert not PageView.objects.filter(visitor__in=hits, is_bot=False).exists()

    def test_three_hits_or_a_slow_drip_is_not(self):
        t0 = datetime(2026, 11, 21, 3, 0, tzinfo=UTC)
        for i in range(3):
            self.make("a", "/", t0 + timedelta(minutes=10 * i))
        for i in range(4):
            self.make("b", "/", t0 + timedelta(hours=1, minutes=5) * i)
        self.run()
        assert not Visitor.objects.filter(is_bot=True).exists()
