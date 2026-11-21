"""/letterboxd/ (accounts.letterboxd_views): the landing page for Letterboxd
users, its two ways in parked under one token until sign-up, and the welcome
page that brings the history over and opens the goal offer."""

import io
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from accounts import letterboxd_sync as sync
from accounts.letterboxd import (
    carry_username,
    claim_pending,
    stash_pending,
    stash_username,
)
from accounts.models import (
    LetterboxdConnection,
    LetterboxdImport,
    PendingLetterboxdImport,
)
from ops.models import Setting
from tests.factories import CollectionFilmFactory, FilmFactory, UserFactory
from tests.test_letterboxd_pending import _export
from tests.test_letterboxd_sync import feed, item

URL = "/letterboxd/"


@pytest.fixture(autouse=True)
def _cache(settings):
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    }
    cache.clear()


@pytest.fixture
def feeds(monkeypatch):
    answers = {}

    def fake(url):
        name = url.split("letterboxd.com/")[1].split("/")[0]
        a = answers.get(name, sync.FeedNotFoundError("HTTP 404"))
        if isinstance(a, Exception):
            raise a
        return a

    monkeypatch.setattr(sync, "_get", fake)
    return answers


@pytest.mark.django_db
class TestThePage:
    def test_a_visitor_gets_the_page_with_its_words_and_its_search_data(self, client):
        page = client.get(URL).content.decode()
        assert "How much of the film canon have you seen?" in page
        assert "Bring your Letterboxd over. CineBrats scores it against" in page
        assert "Upload your export" in page and "Connect your username" in page
        assert (
            "<title>See Your Cinephilia Score From Your Letterboxd · CineBrats</title>"
            in page
        )
        assert 'rel="canonical" href="http://testserver/letterboxd/"' in page
        for name in (
            "letterboxd_landing_view",
            "letterboxd_landing_upload",
            "letterboxd_landing_connect",
        ):
            assert name in page

    def test_every_sign_in_comes_back_to_finish(self, client):
        page = client.get(URL).content.decode()
        assert page.count("next=%2Fletterboxd%2F%3Fwelcome%3D1") == 2  # Google, Apple
        assert 'name="next" value="/letterboxd/?welcome=1"' in page  # email
        assert "Terms &amp; Privacy" in page

    def test_the_search_data_fits_a_result(self):
        from django.test import RequestFactory

        from ops.seo import page_seo

        seo = page_seo(RequestFactory().get(URL), "letterboxd")
        assert len(seo["page_title"]) <= 60
        assert len(seo["meta_description"]) <= 160

    def test_a_returning_member_logged_out_still_sees_it(self, client):
        client.cookies["cb_member"] = "true"
        assert client.get(URL, HTTP_ACCEPT="text/html").status_code == 200

    def test_a_member_is_sent_to_their_letterboxd_settings(self, client):
        client.force_login(UserFactory())
        r = client.get(URL)
        assert r.status_code == 302 and r["Location"] == "/settings/#data-import"

    def test_the_welcome_page_finishes_a_sign_up(self, client):
        client.force_login(UserFactory())
        page = client.get(URL + "?welcome=1").content.decode()
        assert "Bringing your Letterboxd over" in page
        assert "sessionStorage.setItem('cb_goal_offer', 'letterboxd')" in page
        assert "lb_token: token" in page

    def test_it_is_in_the_sitemap(self, client):
        assert b"/letterboxd/</loc>" in client.get("/sitemap.xml").content

    def test_the_email_link_carries_the_parked_token(self, client):
        page = client.get(URL).content.decode()
        assert "read('cb_lb_token', null)" in page


@pytest.mark.django_db
class TestTheExampleCard:
    def test_none_until_someone_is_named(self, client):
        assert '<figure class="lbx__example">' not in client.get(URL).content.decode()

    def test_a_named_public_member(self, client):
        m = UserFactory()
        Setting.objects.update_or_create(
            key="letterboxd_example_member", defaults={"value": m.profile_slug}
        )
        page = client.get(URL).content.decode()
        assert f'src="/{m.profile_slug}/card.png"' in page
        assert "Your score, in sixty seconds" in page

    def test_never_a_private_one(self, client):
        m = UserFactory(profile_private=True)
        Setting.objects.update_or_create(
            key="letterboxd_example_member", defaults={"value": m.profile_slug}
        )
        assert '<figure class="lbx__example">' not in client.get(URL).content.decode()


@pytest.mark.django_db
class TestConnectingAUsername:
    def post(self, client, **data):
        return client.post(reverse("letterboxd_guest_connect"), data)

    def test_a_good_one_is_parked_and_counted_against_the_canon(self, client, feeds):
        canon = FilmFactory(tmdb_id=1366)
        CollectionFilmFactory(film=canon)
        feeds["someone"] = feed(
            item("Rocky", 1976, 1366, "Fri, 20 Nov 2026 10:00:00 +0000"),
            item("Other", 2001, 99, "Thu, 19 Nov 2026 10:00:00 +0000"),
        )
        j = self.post(client, username="SomeOne").json()
        assert (j["ok"], j["username"], j["entries"], j["canon_films"]) == (
            True,
            "someone",
            2,
            1,
        )
        row = PendingLetterboxdImport.objects.get(token=j["token"])
        assert row.sync_username == "someone" and row.film_count == 0

    def test_an_unknown_one_is_said(self, client, feeds):
        r = self.post(client, username="nobody")
        assert r.status_code == 400 and r.json()["error"] == sync.NOT_FOUND
        assert not PendingLetterboxdImport.objects.exists()

    def test_it_joins_an_export_already_parked(self, client, feeds):
        feeds["someone"] = feed(item("A", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000"))
        row = stash_pending(_export())
        j = self.post(client, username="someone", token=row.token).json()
        assert j["token"] == row.token
        row.refresh_from_db()
        assert row.sync_username == "someone" and row.film_count == 2

    def test_tries_are_capped_per_network(self, client, feeds, monkeypatch):
        from accounts import letterboxd_views

        monkeypatch.setattr(letterboxd_views, "CONNECTS_PER_IP_PER_HOUR", 2)
        for _ in range(2):
            self.post(client, username="nobody")
        assert self.post(client, username="nobody").status_code == 429


@pytest.mark.django_db
class TestOneTokenForBoth:
    def test_an_export_after_a_username_takes_it_over(self, client):
        first = stash_username("someone")
        upload = io.BytesIO(_export())
        upload.name = "export.zip"
        j = client.post(
            reverse("onboarding_letterboxd_stash"),
            {"file": upload, "token": first.token},
        ).json()
        row = PendingLetterboxdImport.objects.get(token=j["token"])
        assert row.sync_username == "someone" and row.film_count == 2
        assert not PendingLetterboxdImport.objects.filter(pk=first.pk).exists()

    def test_carrying_ignores_a_claimed_or_unknown_token(self):
        row = stash_pending(_export())
        carry_username(row, "nope")
        claimed = stash_username("x")
        claimed.claimed_by = UserFactory()
        claimed.save()
        carry_username(row, claimed.token)
        row.refresh_from_db()
        assert row.sync_username == ""


@pytest.mark.django_db
class TestClaimingAtSignUp:
    @pytest.fixture
    def spies(self, monkeypatch):
        calls = {"import": [], "connect": []}
        monkeypatch.setattr(
            "accounts.letterboxd.start_import",
            lambda user, **kw: (
                calls["import"].append(kw) or LetterboxdImport.objects.create(user=user)
            ),
        )
        monkeypatch.setattr(
            "accounts.letterboxd_sync.start_connect",
            lambda user, username: calls["connect"].append(username),
        )
        return calls

    def test_a_username_alone_connects_and_imports_nothing(self, spies):
        row = stash_username("someone")
        assert claim_pending(UserFactory(), row.token) is None
        assert spies == {"import": [], "connect": ["someone"]}

    def test_an_export_and_a_username_do_both(self, spies):
        row = stash_pending(_export())
        stash_username("someone", row.token)
        assert claim_pending(UserFactory(), row.token) is not None
        assert len(spies["import"]) == 1 and spies["connect"] == ["someone"]

    def test_the_background_connect_syncs_the_whole_feed(self, feeds, monkeypatch):
        FilmFactory(tmdb_id=1)
        feeds["someone"] = feed(item("A", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000"))
        monkeypatch.setattr(sync, "CONNECT_BUDGET_SECONDS", -1)  # never applies here
        user = UserFactory()
        sync.connect(user, "someone", budget=None)
        conn = LetterboxdConnection.objects.get(user=user)
        assert conn.films_synced == 1 and conn.last_synced_at is not None


@pytest.mark.django_db
class TestTheWelcomeStatus:
    def get(self, client, user):
        client.force_login(user)
        return client.get(reverse("letterboxd_welcome_status")).json()

    def test_nothing_waiting_is_done(self, client):
        assert self.get(client, UserFactory())["done"] is True

    def test_a_running_import_is_waited_for(self, client):
        user = UserFactory()
        LetterboxdImport.objects.create(
            user=user, status=LetterboxdImport.Status.RUNNING, imported=40, total=90
        )
        j = self.get(client, user)
        assert j["done"] is False and j["imported"] == 40

    def test_a_claimed_username_is_waited_for_until_it_syncs(self, client):
        user = UserFactory()
        row = stash_username("someone")
        row.claimed_by, row.claimed_at = user, timezone.now()
        row.save()
        assert self.get(client, user)["done"] is False
        LetterboxdConnection.objects.create(
            user=user, username="someone", last_synced_at=timezone.now(), films_synced=7
        )
        j = self.get(client, user)
        assert j["done"] is True and j["synced"] == 7

    def test_a_feed_that_never_came_is_given_up_on(self, client):
        user = UserFactory()
        row = stash_username("someone")
        row.claimed_by, row.claimed_at = user, timezone.now() - timedelta(minutes=5)
        row.save()
        assert self.get(client, user)["done"] is True

    def test_members_only(self, client):
        assert client.get(reverse("letterboxd_welcome_status")).status_code == 302


@pytest.mark.django_db
def test_the_connect_result_carries_the_projected_score(client, feeds):
    canon = FilmFactory(tmdb_id=1366)
    CollectionFilmFactory(film=canon)
    feeds["someone"] = feed(
        item("Rocky", 1976, 1366, "Fri, 20 Nov 2026 10:00:00 +0000")
    )
    j = client.post(reverse("letterboxd_guest_connect"), {"username": "someone"}).json()
    from scoring.scoring import canon_standing

    assert j["score"] == canon_standing({canon.pk})["score"]
    page = client.get(URL).content.decode()
    assert "worth <b>' + esc(j.score) + ' points</b>" in page


@pytest.mark.django_db
class TestAllauthPagesAreNotPlacesToLand:
    PAGES = (
        "/accounts/login/",
        "/accounts/logout/",
        "/accounts/signup/",
        "/accounts/password/change/",
        "/accounts/password/reset/",
        "/accounts/3rdparty/",
        "/accounts/social/connections/",
        "/accounts/inactive/",
    )

    @pytest.mark.parametrize("path", PAGES)
    def test_a_visitor_goes_to_sign_in(self, client, path):
        r = client.get(path)
        assert r.status_code == 302 and r["Location"] == reverse("welcome")

    @pytest.mark.parametrize("path", PAGES)
    def test_a_member_goes_to_their_page(self, client, path):
        client.force_login(UserFactory())
        r = client.get(path)
        assert r.status_code == 302 and r["Location"] == reverse("my_profile")

    def test_logging_out_still_works_by_post(self, client):
        user = UserFactory()
        client.force_login(user)
        r = client.post("/accounts/logout/")
        assert r.status_code == 302
        assert "_auth_user_id" not in client.session

    def test_a_cancelled_sign_in_says_so(self, client):
        r = client.get("/accounts/3rdparty/login/cancelled/", follow=True)
        assert r.redirect_chain[0][0] == reverse("welcome")
        assert [m.message for m in r.context["messages"]] == ["Sign-in cancelled."]

    def test_a_failed_sign_in_wears_the_site(self):
        from django.template.loader import render_to_string

        html = render_to_string("socialaccount/authentication_error.html", {})
        assert "That sign-in didn&rsquo;t go through" in html
        assert "Third-Party Login Failure" not in html
