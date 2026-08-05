"""Outbound film-log webhooks: SSRF guard, payload, delivery/status, the
fire-on-new-log-only hook, and the settings CRUD. No real network — the HTTP
chokepoint is patched and the suite blocks sockets."""

import hashlib
import hmac
import urllib.error
from unittest.mock import patch

import pytest
from django.urls import reverse

from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    UserFactory,
)
from webhooks import delivery
from webhooks.models import Webhook


@pytest.mark.django_db
class TestModel:
    def test_secret_auto_minted_on_create(self):
        wh = Webhook.objects.create(user=UserFactory(), url="https://example.com/h")
        assert wh.secret and len(wh.secret) >= 32

    def test_secret_not_regenerated(self):
        wh = Webhook.objects.create(user=UserFactory(), url="https://example.com/h")
        original = wh.secret
        wh.enabled = False
        wh.save()
        wh.refresh_from_db()
        assert wh.secret == original

    def test_master_switch_off_by_default(self):
        # the whole feature is opt-in: every user starts with webhooks disabled
        assert UserFactory().webhooks_enabled is False


class TestIsSafeUrl:
    def _resolve(self, ip):
        # socket.getaddrinfo shape: (family, type, proto, canonname, sockaddr)
        return [(2, 1, 6, "", (ip, 443))]

    def test_public_https_ok(self, settings):
        settings.DEBUG = False
        with patch(
            "webhooks.delivery.socket.getaddrinfo",
            return_value=self._resolve("93.184.216.34"),
        ):
            assert delivery.is_safe_url("https://example.com/hook") is True

    def test_http_blocked_in_prod(self, settings):
        settings.DEBUG = False
        with patch(
            "webhooks.delivery.socket.getaddrinfo",
            return_value=self._resolve("93.184.216.34"),
        ):
            assert delivery.is_safe_url("http://example.com/hook") is False

    def test_private_ip_blocked(self, settings):
        settings.DEBUG = False
        with patch(
            "webhooks.delivery.socket.getaddrinfo",
            return_value=self._resolve("10.0.0.5"),
        ):
            assert delivery.is_safe_url("https://internal.example/hook") is False

    def test_loopback_blocked(self, settings):
        settings.DEBUG = False
        with patch(
            "webhooks.delivery.socket.getaddrinfo",
            return_value=self._resolve("127.0.0.1"),
        ):
            assert delivery.is_safe_url("https://localhost/hook") is False

    def test_cloud_metadata_ip_blocked(self, settings):
        settings.DEBUG = False
        with patch(
            "webhooks.delivery.socket.getaddrinfo",
            return_value=self._resolve("169.254.169.254"),
        ):
            assert delivery.is_safe_url("https://meta.example/hook") is False

    def test_bad_scheme_or_garbage_blocked(self, settings):
        settings.DEBUG = False
        # no DNS lookup should even happen for these
        assert delivery.is_safe_url("ftp://example.com/x") is False
        assert delivery.is_safe_url("not a url") is False


@pytest.mark.django_db
class TestBuildPayload:
    def test_shape_and_no_email(self):
        u = UserFactory()
        f = FilmFactory(title="Solaris", director="Andrei Tarkovsky")
        col = CollectionFactory(name="Science Fiction")
        CollectionFilmFactory(collection=col, film=f)
        p = delivery.build_payload(u, f, 0.75)
        assert p["event"] == "film_logged"
        assert p["film"]["title"] == "Solaris"
        assert p["film"]["rating"] == 0.75
        assert p["film"]["tmdb_id"] == f.tmdb_id
        assert p["film"]["director"] == "Andrei Tarkovsky"
        assert p["user"] == {"profile_slug": u.profile_slug}  # slug only, no email
        assert {"name": "Science Fiction", "slug": col.slug} in p["collections"]


@pytest.mark.django_db
class TestDeliver:
    def _wh(self, **kw):
        kw.setdefault("url", "https://example.com/h")
        return Webhook.objects.create(user=UserFactory(), **kw)

    def test_success_records_status_and_resets_streak(self):
        wh = self._wh(failure_count=3)
        with (
            patch("webhooks.delivery.is_safe_url", return_value=True),
            patch("webhooks.delivery._http_post", return_value=200),
        ):
            ok = delivery.deliver(wh, {"event": "film_logged"})
        wh.refresh_from_db()
        assert ok is True
        assert wh.last_status == "200"
        assert wh.failure_count == 0
        assert wh.last_delivered_at is not None

    def test_unsafe_url_blocked_without_network(self):
        wh = self._wh()
        with (
            patch("webhooks.delivery.is_safe_url", return_value=False),
            patch("webhooks.delivery._http_post") as post,
        ):
            ok = delivery.deliver(wh, {"event": "film_logged"})
        wh.refresh_from_db()
        assert ok is False
        assert wh.last_status == "blocked"
        assert not post.called  # never attempted the request
        assert wh.failure_count == 1

    def test_signature_is_hmac_of_body(self):
        wh = self._wh()
        captured = {}

        def fake_post(url, body, headers):
            captured["body"] = body
            captured["headers"] = headers
            return 200

        with (
            patch("webhooks.delivery.is_safe_url", return_value=True),
            patch("webhooks.delivery._http_post", side_effect=fake_post),
        ):
            delivery.deliver(wh, {"event": "film_logged", "x": 1})
        expected = (
            "sha256="
            + hmac.new(wh.secret.encode(), captured["body"], hashlib.sha256).hexdigest()
        )
        assert captured["headers"]["X-CineBrats-Signature"] == expected
        assert captured["headers"]["X-CineBrats-Event"] == "film_logged"
        assert captured["headers"]["Content-Type"] == "application/json"

    def test_http_error_records_code(self):
        wh = self._wh()
        err = urllib.error.HTTPError("http://x", 500, "err", {}, None)
        with (
            patch("webhooks.delivery.is_safe_url", return_value=True),
            patch("webhooks.delivery._http_post", side_effect=err),
        ):
            ok = delivery.deliver(wh, {"event": "film_logged"})
        wh.refresh_from_db()
        assert ok is False
        assert wh.last_status == "500"
        assert wh.failure_count == 1

    def test_auto_disables_after_threshold(self):
        wh = self._wh(failure_count=Webhook.AUTO_DISABLE_AFTER - 1)
        with (
            patch("webhooks.delivery.is_safe_url", return_value=True),
            patch(
                "webhooks.delivery._http_post",
                side_effect=urllib.error.URLError("down"),
            ),
        ):
            delivery.deliver(wh, {"event": "film_logged"})
        wh.refresh_from_db()
        assert wh.failure_count == Webhook.AUTO_DISABLE_AFTER
        assert wh.enabled is False


@pytest.mark.django_db
class TestFire:
    def test_dispatches_only_enabled_hooks(self):
        u = UserFactory(webhooks_enabled=True)
        on = Webhook.objects.create(user=u, url="https://a.example/h", enabled=True)
        Webhook.objects.create(user=u, url="https://b.example/h", enabled=False)
        with patch("webhooks.delivery._dispatch") as disp:
            delivery.fire_film_logged(u, FilmFactory(), 0.5)
        assert disp.called
        assert [h.pk for h in disp.call_args[0][0]] == [on.pk]

    def test_master_switch_off_never_dispatches(self):
        # feature OFF (the default) → no ping even with an enabled webhook configured
        u = UserFactory(webhooks_enabled=False)
        Webhook.objects.create(user=u, url="https://a.example/h", enabled=True)
        with patch("webhooks.delivery._dispatch") as disp:
            delivery.fire_film_logged(u, FilmFactory(), 0.5)
        assert not disp.called

    def test_no_hooks_no_dispatch(self):
        with patch("webhooks.delivery._dispatch") as disp:
            delivery.fire_film_logged(
                UserFactory(webhooks_enabled=True), FilmFactory(), 0.5
            )
        assert not disp.called

    def test_best_effort_never_raises(self):
        u = UserFactory(webhooks_enabled=True)
        Webhook.objects.create(user=u, url="https://a.example/h")
        with patch("webhooks.delivery._dispatch", side_effect=RuntimeError("boom")):
            result = delivery.fire_film_logged(u, FilmFactory(), 0.5)
        assert result is None  # swallowed the error and returned normally


@pytest.mark.django_db
class TestLogViewHook:
    def test_fires_on_new_log(self, member, member_client):
        f = FilmFactory(poster_path="/p.jpg")
        with patch("webhooks.delivery.fire_film_logged") as fire:
            r = member_client.post(reverse("log_film", args=[f.id]), {"rating": "0.8"})
        assert r.status_code == 200
        # the view calls fire_film_logged on every new log; the master switch is
        # enforced INSIDE fire_film_logged (see TestFire), so the hook always runs.
        assert fire.called

    def test_does_not_fire_on_rerate(self, member, member_client):
        from accounts.models import UserFilm

        f = FilmFactory(poster_path="/p.jpg")
        UserFilm.objects.create(user=member, film=f, rating=0.5)  # already logged
        with patch("webhooks.delivery.fire_film_logged") as fire:
            member_client.post(reverse("log_film", args=[f.id]), {"rating": "0.9"})
        assert not fire.called  # re-rate → created False → no ping


@pytest.mark.django_db
class TestWebhookViews:
    def test_add_valid_url(self, member, member_client):
        with patch("webhooks.views.is_safe_url", return_value=True):
            r = member_client.post(
                reverse("webhook_add"), {"url": "https://hooks.zapier.com/x"}
            )
        assert r.status_code == 302
        assert member.webhooks.count() == 1

    def test_add_rejects_unsafe_url(self, member, member_client):
        with patch("webhooks.views.is_safe_url", return_value=False):
            member_client.post(reverse("webhook_add"), {"url": "https://10.0.0.1/x"})
        assert member.webhooks.count() == 0

    def test_add_enforces_cap(self, member, member_client):
        for i in range(Webhook.MAX_PER_USER):
            Webhook.objects.create(user=member, url=f"https://e{i}.example/h")
        with patch("webhooks.views.is_safe_url", return_value=True):
            member_client.post(
                reverse("webhook_add"), {"url": "https://over.example/h"}
            )
        assert member.webhooks.count() == Webhook.MAX_PER_USER

    def test_delete_is_owner_scoped(self, member_client):
        other = Webhook.objects.create(user=UserFactory(), url="https://x.example/h")
        member_client.post(reverse("webhook_delete", args=[other.pk]))
        assert Webhook.objects.filter(pk=other.pk).exists()  # not the owner → untouched

    def test_toggle_and_reenable_clears_streak(self, member, member_client):
        wh = Webhook.objects.create(
            user=member, url="https://x.example/h", enabled=True, failure_count=5
        )
        member_client.post(reverse("webhook_toggle", args=[wh.pk]))
        wh.refresh_from_db()
        assert wh.enabled is False
        member_client.post(reverse("webhook_toggle", args=[wh.pk]))
        wh.refresh_from_db()
        assert wh.enabled is True
        assert wh.failure_count == 0  # re-enabling resets the failure streak

    def test_settings_page_shows_integrations_card(self, member, member_client):
        Webhook.objects.create(user=member, url="https://shown.example/hook")
        body = member_client.get(reverse("account_settings")).content.decode()
        assert "Integrations" in body
        assert "https://shown.example/hook" in body
        assert "Enable webhooks" in body  # the master switch is rendered

    def test_master_toggle_enables_and_disables(self, member, member_client):
        assert member.webhooks_enabled is False  # default off
        member_client.post(
            reverse("account_settings"),
            {"form": "webhooks_enabled", "webhooks_enabled": "on"},
        )
        member.refresh_from_db()
        assert member.webhooks_enabled is True
        member_client.post(  # unchecked box → absent from POST → disabled
            reverse("account_settings"), {"form": "webhooks_enabled"}
        )
        member.refresh_from_db()
        assert member.webhooks_enabled is False
