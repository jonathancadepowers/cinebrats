"""/letterboxd/ (accounts.letterboxd_views): the landing page for Letterboxd
users, its one way in (the export, parked until sign-up), and the welcome page
that brings the history over, offers to keep it in sync, and opens the goal
offer."""

from datetime import timedelta

import pytest
from django.core.cache import cache
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from accounts import letterboxd_sync as sync
from accounts.letterboxd import claim_pending, serialize_parsed, stash_pending
from accounts.models import (
    LetterboxdConnection,
    LetterboxdImport,
    PendingLetterboxdImport,
    UserFilm,
)
from ops.models import Setting
from tests.factories import FilmFactory, UserFactory
from tests.test_letterboxd_pending import _export
from tests.test_letterboxd_sync import feed, item

URL = "/letterboxd/"


@pytest.fixture(autouse=True)
def _cache(settings):
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    }
    cache.clear()


def parked_username(name, row=None):
    """A username parked by the landing page's old Connect box, before it was
    removed: such rows can still be claimed for up to 14 days."""
    if row is None:
        row = PendingLetterboxdImport.objects.create(
            token=PendingLetterboxdImport.new_token(),
            payload=serialize_parsed([], []),
        )
    row.sync_username = name
    row.save(update_fields=["sync_username"])
    return row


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
        assert "<span>Find out how deep into film you&rsquo;ve gone.</span>" in page
        assert "<span>Then go deeper.</span>" in page
        assert "For Letterboxd members" in page
        assert "Sixty seconds later you have a Cinephilia Score, how much of" in page
        assert "a plan for going deeper: three collections to finish next." in page
        assert "logged everything" not in page
        assert "Get your score" in page and ">Upload your export</button>" in page
        assert (
            "<title>See Your Cinephilia Score From Your Letterboxd · CineBrats</title>"
            in page
        )
        assert 'rel="canonical" href="http://testserver/letterboxd/"' in page
        for name in ("letterboxd_landing_view", "letterboxd_landing_upload"):
            assert name in page

    def test_the_export_is_the_only_way_in(self, client):
        page = client.get(URL).content.decode()
        for gone in (
            "Connect your username",
            "Letterboxd username",
            "letterboxd_landing_connect",
            "/letterboxd/connect/",
            "recent diary films",
        ):
            assert gone not in page
        with pytest.raises(NoReverseMatch):
            reverse("letterboxd_guest_connect")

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

    def test_the_welcome_page_offers_to_keep_it_in_sync(self, client):
        client.force_login(UserFactory())
        page = client.get(URL + "?welcome=1").content.decode()
        assert "Keep it in sync?" in page
        assert (
            "Enter your Letterboxd username and every film you log there lands "
            "here on its own." in page
        )
        assert reverse("letterboxd_connect") in page
        assert "'Skip'" in page
        assert "letterboxd_welcome_connect" in page
        assert "letterboxd_welcome_connect_skip" in page
        # the one question is the only thing on the page
        assert ".cb-onb-toast{visibility:hidden}" in page

    def test_it_is_in_the_sitemap(self, client):
        assert b"/letterboxd/</loc>" in client.get("/sitemap.xml").content

    def test_the_email_link_carries_the_parked_token(self, client):
        page = client.get(URL).content.decode()
        assert "read('cb_lb_token', null)" in page


@pytest.mark.django_db
class TestTheRedesign:
    """docs/growth/letterboxd-landing-redesign.md: the copy, and the upload
    card turning into the score from what the stash already answers."""

    def test_the_copy_is_the_briefs(self, client):
        page = client.get(URL).content.decode()
        for words in (
            "<b>Drop the .zip here.</b> Your whole history comes over, lists included.",
            "One click on their site; it arrives as a .zip.",
            "Read once, parked until you sign up. We never touch your Letterboxd account.",
            "Seven Samurai moves it more than a hidden gem.",
            "Accept with a tap; the score follows you as you log.",
            "why it earns your evening and what to know first. No spoilers.",
            "<span>Letterboxd remembers what you&rsquo;ve seen.</span>",
            "<span>CineBrats tells you what it&rsquo;s worth.</span>",
            "Your score is one sign-in away.",
            "Free. No password; sign in with Google, Apple or an email link.",
        ):
            assert words in page, words

    def test_the_canon_size_is_the_canons(self, client):
        from accounts.templatetags.cb_text import commas
        from scoring.scoring import catalog_stats

        page = client.get(URL).content.decode()
        assert f"the {commas(catalog_stats()['film_count'])}-film canon" in page

    def test_the_card_becomes_the_score(self, client):
        page = client.get(URL).content.decode()
        assert "data-lbx-reveal hidden" in page  # nothing shown until a read
        for piece in (
            "countTo(q('[data-lbx-n]'), j.score)",  # ends on the server's text
            "canon films seen",
            "%</b> of the max",
            "Your score is parked.",
            "Sign up to claim it →",
            "Upload a different export",
            "points are parked.",
            "Sign up to claim them. Your films, dates and lists come with you.",
            "prefers-reduced-motion:reduce",
        ):
            assert piece in page, piece

    def test_the_stash_answers_everything_the_reveal_reads(self, client):
        import io

        upload = io.BytesIO(_export())
        upload.name = "export.zip"
        j = client.post(reverse("onboarding_letterboxd_stash"), {"file": upload}).json()
        assert j["ok"] is True
        assert {"score", "films", "canon_films", "token"} <= set(j)
        assert {"pct", "canon_total"} <= set(j["standing"])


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
        # the card stands alone: no heading over it, no caption under it
        figure = page[page.index('<figure class="lbx__example">') :]
        figure = figure[: figure.index("</figure>")]
        assert "<figcaption" not in figure and "<h2" not in figure

    def test_never_a_private_one(self, client):
        m = UserFactory(profile_private=True)
        Setting.objects.update_or_create(
            key="letterboxd_example_member", defaults={"value": m.profile_slug}
        )
        assert '<figure class="lbx__example">' not in client.get(URL).content.decode()


@pytest.mark.django_db
class TestTheWelcomePageClaimsFirst:
    """A parked export must be claimed before the page waits on anything: a
    run of v383 went straight to the sync step with the export never claimed,
    because the token had been saved as bare text and read as nothing."""

    def flush(self, client, token):
        return client.post(
            "/guest/import/",
            data={"films": {}, "goals": [], "answers": {}, "lb_token": token},
            content_type="application/json",
        ).json()

    def test_a_claim_that_took_says_so_and_starts_the_import(self, client, monkeypatch):
        monkeypatch.setattr(
            "accounts.letterboxd.start_import",
            lambda user, **kw: LetterboxdImport.objects.create(user=user),
        )
        user = UserFactory()
        client.force_login(user)
        row = stash_pending(_export())
        j = self.flush(client, row.token)
        assert j["lb_claimed"] is True and j["lb_import_id"] is not None
        row.refresh_from_db()
        assert row.claimed_by == user

    def test_an_unknown_token_is_not_claimed(self, client):
        client.force_login(UserFactory())
        assert self.flush(client, "no-such-token")["lb_claimed"] is False

    def test_someone_elses_export_is_not_claimed(self, client):
        row = stash_pending(_export())
        row.claimed_by, row.claimed_at = UserFactory(), timezone.now()
        row.save()
        client.force_login(UserFactory())
        assert self.flush(client, row.token)["lb_claimed"] is False

    def test_the_page_reads_a_bare_token_and_says_a_failed_claim(self, client):
        client.force_login(UserFactory())
        page = client.get(URL + "?welcome=1").content.decode()
        assert "/^[A-Za-z0-9_-]{8,64}$/.test(raw || '')" in page  # bare text
        assert "!j.lb_claimed) return failed()" in page
        assert "Your export didn&rsquo;t come over" in page and "Try again" in page
        assert "letterboxd_welcome_claim" in page
        # the claim comes first: nothing polls until it has answered
        assert page.index("function claim()") < page.rindex("claim();")
        assert "}).catch(function () {}).then(poll)" not in page

    def test_the_landing_and_the_email_form_read_a_bare_token_too(self, client):
        page = client.get(URL).content.decode()
        assert page.count("/^[A-Za-z0-9_-]{8,64}$/.test(") == 2

    def test_the_status_carries_the_score_once_done(self, client):
        user = UserFactory()
        client.force_login(user)
        url = reverse("letterboxd_welcome_status")
        j = client.get(url).json()
        assert j["done"] is True and j["score"] == "0.00" and j["pct"].endswith("%")
        LetterboxdImport.objects.create(
            user=user, status=LetterboxdImport.Status.RUNNING
        )
        assert "score" not in client.get(url).json()


@pytest.mark.django_db
class TestKeepingItInSync:
    """The welcome step posts to the /settings connect: with the history
    already imported, the sync only adds what is new."""

    def connect(self, client, name):
        return client.post(
            reverse("letterboxd_connect"),
            {"username": name},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        ).json()

    def test_after_an_import_it_only_adds(self, client, feeds):
        old, new = FilmFactory(tmdb_id=1), FilmFactory(tmdb_id=2)
        user = UserFactory()
        UserFilm.objects.create(user=user, film=old)  # brought over by the export
        feeds["someone"] = feed(
            item("Old", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000", rating=""),
            item("New", 2001, 2, "Fri, 20 Nov 2026 10:00:00 +0000", rating=""),
        )
        client.force_login(user)
        j = self.connect(client, "someone")
        assert j["ok"] is True and j["logged"] == 1
        assert set(
            UserFilm.objects.filter(user=user).values_list("film_id", flat=True)
        ) == {old.pk, new.pk}

    def test_an_unknown_username_is_said(self, client, feeds):
        client.force_login(UserFactory())
        j = self.connect(client, "nobody")
        assert j["ok"] is False and j["message"] == sync.NOT_FOUND

    def test_the_status_says_whether_there_is_anything_to_ask(self, client):
        user = UserFactory()
        client.force_login(user)
        url = reverse("letterboxd_welcome_status")
        assert client.get(url).json()["username"] == ""  # ask
        LetterboxdConnection.objects.create(
            user=user, username="someone", last_synced_at=timezone.now()
        )
        assert client.get(url).json()["username"] == "someone"  # don't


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
        row = parked_username("someone")
        assert claim_pending(UserFactory(), row.token) is None
        assert spies == {"import": [], "connect": ["someone"]}

    def test_an_export_and_a_username_do_both(self, spies):
        row = parked_username("someone", stash_pending(_export()))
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
        row = parked_username("someone")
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
        row = parked_username("someone")
        row.claimed_by, row.claimed_at = user, timezone.now() - timedelta(minutes=5)
        row.save()
        assert self.get(client, user)["done"] is True

    def test_members_only(self, client):
        assert client.get(reverse("letterboxd_welcome_status")).status_code == 302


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
