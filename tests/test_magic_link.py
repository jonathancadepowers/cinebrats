"""Passwordless email sign-in (magic links).

Covers the token model (single-use, 1h expiry, hash-only storage), the request
view (send / validate / throttle / open-redirect guard / guest-payload capture),
and the verify view (create-or-sign-in, verified EmailAddress, signup signal,
carried guest-data import, expired/used → friendly page not a login). Also guards
that the "Continue with email" button renders on every sign-in surface.
"""

import contextlib
import json
import re
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from accounts.models import Goal, MagicLinkToken, UserFilm
from tests.factories import CollectionFactory, FilmFactory, UserFactory

VERIFY_RE = re.compile(r"/accounts/email/verify/[^\s\"<]+")


@pytest.fixture(autouse=True)
def _clear_throttle_cache():
    # The per-IP throttle counter lives in the (non-DB-rolled-back) cache; reset
    # it between tests so counts don't leak. Best-effort — the cache table may not
    # exist in the test DB, in which case the throttle simply no-ops.
    with contextlib.suppress(Exception):
        cache.clear()
    yield


def _request(client, email, **body):
    body["email"] = email
    return client.post(
        reverse("magic_link_request"),
        data=json.dumps(body),
        content_type="application/json",
    )


def _link_from(mailoutbox):
    return VERIFY_RE.search(mailoutbox[-1].body).group(0)


# --------------------------------------------------------------------------- #
# Model                                                                        #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestMagicLinkToken:
    def test_issue_stores_hash_not_raw_and_normalizes_email(self):
        obj, raw = MagicLinkToken.issue("Mixed@Case.COM")
        assert obj.email == "mixed@case.com"
        assert raw not in (obj.token_hash, "")
        assert obj.token_hash == MagicLinkToken._hash(raw)
        assert len(obj.token_hash) == 64  # sha256 hex

    def test_consume_valid_returns_row_and_burns_it(self):
        _obj, raw = MagicLinkToken.issue("a@b.com")
        got = MagicLinkToken.consume(raw)
        assert got is not None
        assert got.used_at is not None

    def test_consume_is_single_use(self):
        _obj, raw = MagicLinkToken.issue("a@b.com")
        assert MagicLinkToken.consume(raw) is not None
        assert MagicLinkToken.consume(raw) is None  # second time: already used

    def test_consume_rejects_expired(self):
        obj, raw = MagicLinkToken.issue("a@b.com")
        old = timezone.now() - (MagicLinkToken.TTL + timedelta(minutes=1))
        MagicLinkToken.objects.filter(pk=obj.pk).update(created_at=old)
        assert MagicLinkToken.consume(raw) is None

    def test_consume_unknown_token_is_none(self):
        assert MagicLinkToken.consume("nope") is None
        assert MagicLinkToken.consume("") is None


# --------------------------------------------------------------------------- #
# Request view                                                                 #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestRequestView:
    def test_sends_link_and_mints_token(self, anon_client, mailoutbox):
        r = _request(anon_client, "new@example.com")
        assert r.status_code == 200 and r.json() == {"ok": True, "existing": False}
        assert len(mailoutbox) == 1
        assert MagicLinkToken.objects.filter(email="new@example.com").count() == 1
        assert "/accounts/email/verify/" in mailoutbox[0].body

    def test_invalid_email_rejected(self, anon_client, mailoutbox):
        r = _request(anon_client, "not-an-email")
        assert r.status_code == 400 and r.json()["ok"] is False
        assert len(mailoutbox) == 0
        assert MagicLinkToken.objects.count() == 0

    def test_external_next_is_sanitized(self, anon_client, mailoutbox):
        _request(anon_client, "n@example.com", next="https://evil.example/steal")
        assert MagicLinkToken.objects.get().next_url == "/"

    def test_safe_next_is_kept(self, anon_client, mailoutbox):
        _request(anon_client, "n@example.com", next="/settings/")
        assert MagicLinkToken.objects.get().next_url == "/settings/"

    def test_guest_payload_captured_and_bounded(self, anon_client, mailoutbox):
        big = {str(i): 0.5 for i in range(500)}  # over MAX_GUEST_FILMS (200)
        _request(anon_client, "n@example.com", films=big, goals=[1, 2], paired=True)
        gp = MagicLinkToken.objects.get().guest_payload
        assert len(gp["films"]) == 200
        assert gp["paired"] is True

    def test_per_email_throttle_stops_extra_mail(self, anon_client, mailoutbox):
        from accounts.magiclink import MAX_PER_EMAIL_PER_HOUR

        for _ in range(MAX_PER_EMAIL_PER_HOUR):
            assert _request(anon_client, "spammy@example.com").status_code == 200
        assert len(mailoutbox) == MAX_PER_EMAIL_PER_HOUR
        # over budget: still a friendly 200, but no new mail is sent
        r = _request(anon_client, "spammy@example.com")
        assert r.status_code == 200 and r.json() == {"ok": True, "existing": False}
        assert len(mailoutbox) == MAX_PER_EMAIL_PER_HOUR

    def test_get_is_rejected(self, anon_client):
        assert anon_client.get(reverse("magic_link_request")).status_code == 405


# --------------------------------------------------------------------------- #
# Abuse: the Nov 2026 bot posted the plain HTML form from addresses rotating   #
# within one /24, mailing sign-in links to strangers.                          #
# --------------------------------------------------------------------------- #
@pytest.fixture
def counting_cache(settings):
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    }
    cache.clear()
    yield
    cache.clear()


def _from(client, email, ip):
    return client.post(
        reverse("magic_link_request"),
        data=json.dumps({"email": email, "paired": False}),
        content_type="application/json",
        HTTP_CF_CONNECTING_IP=ip,
    )


@pytest.mark.django_db
class TestAbuse:
    def test_the_plain_form_sends_nothing(self, anon_client, mailoutbox):
        r = anon_client.post(
            reverse("magic_link_request"),
            {"email": "stranger@example.com", "next": "/canon/"},
        )
        assert r.status_code == 200  # looks sent, so a bot learns nothing
        assert len(mailoutbox) == 0
        assert MagicLinkToken.objects.count() == 0

    def test_the_address_is_the_one_cloudflare_saw(self, rf):
        from accounts.magiclink import _client_ip

        req = rf.post(
            "/", HTTP_CF_CONNECTING_IP="2.26.150.151", HTTP_X_FORWARDED_FOR="9.9.9.9"
        )
        assert _client_ip(req) == "2.26.150.151"

    def test_addresses_are_grouped_by_network(self):
        from accounts.magiclink import _network

        assert _network("2.26.150.151") == _network("2.26.150.158")
        assert _network("2.26.150.151") != _network("2.26.151.151")
        assert _network("2001:db8:1:2::1") == _network("2001:db8:1:ffff::9")
        assert _network("not-an-ip") == "not-an-ip"

    def test_a_rotating_network_shares_one_budget(
        self, anon_client, mailoutbox, counting_cache
    ):
        from accounts.magiclink import MAX_PER_NETWORK_PER_HOUR

        for i in range(MAX_PER_NETWORK_PER_HOUR + 5):
            r = _from(anon_client, f"victim{i}@example.com", f"2.26.150.{150 + i}")
            assert r.status_code == 200
        assert len(mailoutbox) == MAX_PER_NETWORK_PER_HOUR
        _from(anon_client, "someone@example.com", "81.2.69.160")
        assert len(mailoutbox) == MAX_PER_NETWORK_PER_HOUR + 1

    def test_a_filled_honeypot_looks_sent_and_sends_nothing(
        self, anon_client, mailoutbox
    ):
        r = _request(anon_client, "stranger@example.com", comment="hello")
        assert r.status_code == 200 and r.json() == {"ok": True, "existing": False}
        assert len(mailoutbox) == 0
        assert MagicLinkToken.objects.count() == 0

    def test_an_empty_honeypot_is_a_person(self, anon_client, mailoutbox):
        _request(anon_client, "person@example.com", comment="")
        assert len(mailoutbox) == 1

    def test_the_honeypot_is_on_the_form_out_of_sight(self, anon_client):
        body = anon_client.get("/welcome/").content.decode()
        field = re.search(r'<input[^>]*name="comment"[^>]*>', body).group(0)
        assert 'type="hidden"' not in field
        assert 'tabindex="-1"' in field and "emlsi__hp" in field
        assert re.search(r"\.emlsi__hp\{[^}]*left:-9999px", body)

    def test_the_site_wide_ceiling_is_fifteen_an_hour(self):
        from accounts.magiclink import MAX_SITEWIDE_PER_HOUR

        assert MAX_SITEWIDE_PER_HOUR == 15

    def test_the_whole_site_has_a_ceiling_and_says_so_once(
        self, anon_client, mailoutbox, counting_cache, monkeypatch
    ):
        from accounts import magiclink
        from ops.models import InfraNotification

        monkeypatch.setattr(magiclink, "MAX_SITEWIDE_PER_HOUR", 3)
        for i in range(6):
            _from(anon_client, f"v{i}@example.com", f"10.{i}.0.1")
        assert len(mailoutbox) == 3
        alerts = InfraNotification.objects.filter(source="magic_link")
        assert alerts.count() == 1
        assert "limit" in alerts.get().title.lower()


# --------------------------------------------------------------------------- #
# Verify view                                                                  #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
class TestVerifyView:
    def test_new_user_created_logged_in_and_landed(self, anon_client, mailoutbox):
        _request(anon_client, "fresh@example.com")
        link = _link_from(mailoutbox)
        r = anon_client.post(link)
        assert r.status_code == 302 and r.headers["Location"] == "/"
        assert "_auth_user_id" in anon_client.session
        from django.contrib.auth import get_user_model

        assert get_user_model().objects.filter(email="fresh@example.com").exists()

    def test_get_is_prefetch_safe_only_post_consumes(self, anon_client, mailoutbox):
        # Email scanners/prefetchers issue a GET — it must NOT burn the token or
        # sign anyone in (just show the confirm page). Only the human's POST consumes.
        _request(anon_client, "prefetch@example.com")
        link = _link_from(mailoutbox)
        r = anon_client.get(link)  # a scanner-style prefetch
        assert r.status_code == 200  # the confirm page, not a sign-in redirect
        assert "_auth_user_id" not in anon_client.session
        assert MagicLinkToken.objects.get().used_at is None  # token NOT burned
        r2 = anon_client.post(link)  # the human clicks the confirm button
        assert r2.status_code == 302 and "_auth_user_id" in anon_client.session

    def test_verified_emailaddress_created(self, anon_client, mailoutbox):
        _request(anon_client, "fresh@example.com")
        anon_client.post(_link_from(mailoutbox))
        from allauth.account.models import EmailAddress

        assert EmailAddress.objects.filter(
            email="fresh@example.com", verified=True, primary=True
        ).exists()

    def test_new_signup_fires_signal_flag(self, anon_client, mailoutbox):
        _request(anon_client, "fresh@example.com")
        anon_client.post(_link_from(mailoutbox))
        # allauth's user_signed_up → accounts.signals sets the analytics flag
        assert anon_client.session.get("cb_signed_up") is True

    def test_existing_user_signs_in_without_duplicate(self, anon_client, mailoutbox):
        UserFactory(email="member@example.com")
        _request(anon_client, "member@example.com")
        r = anon_client.post(_link_from(mailoutbox))
        assert r.status_code == 302
        assert "_auth_user_id" in anon_client.session
        from django.contrib.auth import get_user_model

        assert get_user_model().objects.filter(email="member@example.com").count() == 1

    def test_carries_guest_films_and_goals_cross_browser(self, mailoutbox):
        # Request the link in one client (guest data), open it in a DIFFERENT
        # client (no shared localStorage) — the payload still imports server-side.
        from django.test import Client

        film = FilmFactory()
        coll = CollectionFactory()
        requester = Client()
        _request(
            requester,
            "cross@example.com",
            films={str(film.id): 0.8},
            goals=[coll.id],
        )
        opener = Client()  # a "different browser"
        opener.post(_link_from(mailoutbox))
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.get(email="cross@example.com")
        assert UserFilm.objects.filter(user=user, film=film).exists()
        assert Goal.objects.filter(user=user, collection=coll).exists()

    def test_paired_persists_taste_answers(self, anon_client, mailoutbox):
        coll = CollectionFactory()
        _request(
            anon_client,
            "taste@example.com",
            goals=[coll.id],
            paired=True,
            answers={
                "foreign": "yes",
                "oldest_decade": "1970s",
                "focus": ["Movements"],
            },
        )
        anon_client.post(_link_from(mailoutbox))
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.get(email="taste@example.com")
        assert user.taste_oldest_decade == "1970s"
        assert user.taste_collection_types == ["Movements"]
        assert user.last_ai_use_at is not None

    def test_expired_or_used_link_shows_friendly_page_not_login(
        self, anon_client, mailoutbox
    ):
        _request(anon_client, "fresh@example.com")
        link = _link_from(mailoutbox)
        anon_client.post(link)  # burn it
        opener = anon_client.__class__()
        r = opener.get(link)  # reuse → invalid
        assert r.status_code == 410
        assert "_auth_user_id" not in opener.session
        assert b"expired" in r.content.lower()

    def test_custom_safe_next_is_honored(self, anon_client, mailoutbox):
        _request(anon_client, "fresh@example.com", next="/settings/")
        r = anon_client.post(_link_from(mailoutbox))
        assert r.headers["Location"] == "/settings/"


# --------------------------------------------------------------------------- #
# UI surfaces                                                                  #
# --------------------------------------------------------------------------- #
@pytest.mark.django_db
@pytest.mark.parametrize("path", ["/welcome/", "/canon/"])
def test_email_button_renders_on_all_signin_surfaces(anon_client, path):
    html = anon_client.get(path).content.decode()
    assert "Continue with email" in html
    assert reverse("magic_link_request") in html
    # the shared controller/styles are included exactly once per page
    assert html.count(".sgn__btn--email{") == 1
