"""Our own traffic is never recorded (analytics.recording.tracking_off): staff,
a browser once signed in as staff, and the networks listed on /admin -> Our
networks. Nothing is written and no cookie is set, exactly as for a request
the analytics never saw."""

import json

import pytest
from django.urls import reverse
from django.utils import timezone

from analytics import recording
from analytics.models import Event, ExcludedNetwork, PageView, Visitor
from tests.factories import UserFactory

BROWSER = {
    "HTTP_ACCEPT": "text/html",
    "HTTP_ACCEPT_LANGUAGE": "en",
    "HTTP_USER_AGENT": "Mozilla/5.0 Chrome/131",
    "HTTP_CF_CONNECTING_IP": "81.2.69.160",
}
OTHER_NETWORK = {**BROWSER, "HTTP_CF_CONNECTING_IP": "203.0.113.9"}


@pytest.fixture(autouse=True)
def _own_cache(settings):
    settings.CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    }
    settings.ANALYTICS_ENABLED = True


def _exclude(client, label="home"):
    """Exclude BROWSER's network the way the admin page does."""
    staff = UserFactory(is_staff=True)
    client.force_login(staff)
    client.post(reverse("siteadmin:networks_add"), {"label": label}, **BROWSER)
    client.logout()


def _event(client, **extra):
    return client.post(
        reverse("analytics_event"),
        data=json.dumps({"n": "film_rated"}),
        content_type="text/plain",
        **extra,
    )


@pytest.mark.django_db
class TestExcludedNetworks:
    def test_nothing_from_an_excluded_network(self, client):
        _exclude(client)
        resp = client.get("/canon/", **BROWSER)
        assert recording.COOKIE not in resp.cookies
        assert not Visitor.objects.exists() and not PageView.objects.exists()

    def test_an_event_from_it_is_dropped(self, client):
        client.get("/canon/", **BROWSER)  # a visitor, before the network is excluded
        _exclude(client)
        assert _event(client, **BROWSER).status_code == 204
        assert not Event.objects.exists()

    def test_another_network_is_still_recorded(self, client):
        _exclude(client)
        client.get("/canon/", **OTHER_NETWORK)
        assert PageView.objects.count() == 1

    def test_the_address_is_never_stored(self, client):
        _exclude(client)
        stored = json.dumps(
            list(ExcludedNetwork.objects.values("network_hash", "label"))
        )
        assert "81.2.69" not in stored
        assert len(ExcludedNetwork.objects.get().network_hash) == 64

    def test_removing_it_records_again(self, client):
        _exclude(client)
        staff = UserFactory(is_staff=True)
        client.force_login(staff)
        client.post(
            reverse(
                "siteadmin:networks_remove", args=[ExcludedNetwork.objects.get().pk]
            )
        )
        client.logout()
        client.get("/canon/", **BROWSER)
        assert PageView.objects.count() == 1


@pytest.mark.django_db
class TestStaff:
    def test_a_staff_member_is_never_recorded(self, client):
        client.force_login(UserFactory(is_staff=True))
        resp = client.get("/canon/", **OTHER_NETWORK)
        assert recording.COOKIE not in resp.cookies
        assert not PageView.objects.exists()
        _event(client, **OTHER_NETWORK)
        assert not Event.objects.exists()

    def test_a_browser_once_signed_in_as_staff_is_not_either(self, client):
        staff = UserFactory(is_staff=True)
        Visitor.objects.create(
            vid="a" * 32,
            first_seen_at=timezone.now(),
            last_seen_at=timezone.now(),
            user=staff,
        )
        client.cookies[recording.COOKIE] = "a" * 32
        client.get("/canon/", **OTHER_NETWORK)
        assert not PageView.objects.exists()

    def test_a_member_on_another_network_is_recorded(self, client):
        member = UserFactory()
        client.force_login(member)
        client.get("/canon/", **OTHER_NETWORK)
        assert PageView.objects.get().user_id == member.pk


@pytest.mark.django_db
class TestTheAdminPage:
    def test_it_adds_lists_and_removes(self, client):
        staff = UserFactory(is_staff=True)
        client.force_login(staff)
        url = reverse("siteadmin:networks")
        assert "Exclude this network" in client.get(url, **BROWSER).content.decode()
        client.post(reverse("siteadmin:networks_add"), {"label": "office"}, **BROWSER)
        body = client.get(url, **BROWSER).content.decode()
        assert "office" in body and "this one" in body
        assert "Exclude this network" not in body  # this network is already in
        net = ExcludedNetwork.objects.get()
        assert net.added_by_id == staff.pk
        client.post(reverse("siteadmin:networks_remove", args=[net.pk]))
        assert not ExcludedNetwork.objects.exists()

    def test_a_label_is_required(self, client):
        client.force_login(UserFactory(is_staff=True))
        client.post(reverse("siteadmin:networks_add"), {"label": "  "}, **BROWSER)
        assert not ExcludedNetwork.objects.exists()

    def test_staff_only(self, client, member_client):
        assert member_client.get(reverse("siteadmin:networks")).status_code == 302
        assert client.post(reverse("siteadmin:networks_add")).status_code == 302

    def test_the_nav_names_it(self, client):
        client.force_login(UserFactory(is_staff=True))
        body = client.get(reverse("siteadmin:dashboard")).content.decode()
        assert "Our networks" in body and ">Cookies<" not in body


@pytest.mark.django_db
class TestThePurge:
    def test_staff_rows_go_and_members_stay(self):
        import importlib

        from django.apps import apps

        staff, member = UserFactory(is_staff=True), UserFactory()
        now = timezone.now()
        ours = Visitor.objects.create(
            vid="b" * 32, first_seen_at=now, last_seen_at=now, user=staff
        )
        theirs = Visitor.objects.create(
            vid="c" * 32, first_seen_at=now, last_seen_at=now, user=member
        )
        anon = Visitor.objects.create(vid="d" * 32, first_seen_at=now, last_seen_at=now)
        PageView.objects.create(visitor=ours, at=now, path="/", status=200)
        PageView.objects.create(visitor=theirs, at=now, path="/", status=200)
        PageView.objects.create(visitor=anon, at=now, path="/", status=200, user=staff)
        importlib.import_module("analytics.migrations.0003_purge_staff_rows").forward(
            apps, None
        )
        assert set(Visitor.objects.values_list("vid", flat=True)) == {
            "c" * 32,
            "d" * 32,
        }
        assert PageView.objects.count() == 1


@pytest.mark.django_db
class TestDeletingAnAccount:
    def test_it_deletes_the_members_visitors_and_their_rows(self):
        member, other = UserFactory(), UserFactory()
        now = timezone.now()
        mine = Visitor.objects.create(
            vid="e" * 32, first_seen_at=now, last_seen_at=now, user=member
        )
        theirs = Visitor.objects.create(
            vid="f" * 32, first_seen_at=now, last_seen_at=now, user=other
        )
        PageView.objects.create(visitor=mine, at=now, path="/", status=200, user=member)
        Event.objects.create(visitor=mine, at=now, name="film_rated", user=member)
        PageView.objects.create(visitor=theirs, at=now, path="/", status=200)
        member.delete()
        assert list(Visitor.objects.values_list("pk", flat=True)) == [theirs.pk]
        assert PageView.objects.count() == 1 and not Event.objects.exists()


@pytest.mark.django_db
class TestThePrivacyWording:
    def test_signed_in_usage_is_said_to_be_tied_to_the_account(self):
        from ops.models import Faq

        answer = Faq.objects.get(
            slug="what-data-does-cinebrats-collect-and-how-is-it-han"
        ).answer
        assert "tied to your account" in answer
        assert "Anonymous analytics" not in answer
        assert "in aggregate" not in answer
        assert "your name and email address" not in answer
        assert "13 months" in answer

    def test_deletion_says_usage_is_deleted_too(self):
        from ops.models import Faq

        answer = Faq.objects.get(slug="how-do-i-delete-my-account-and-my-data").answer
        assert "the pages you visited and the features you used" in answer
        assert "aggregate analytics" not in answer
