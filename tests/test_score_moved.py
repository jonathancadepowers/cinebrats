"""The score-moved notification (accounts.mail_sync): after a scheduled
Letterboxd sync logs films and raises the score, a toast on the next visit
and, at most once a day, an email."""

from datetime import UTC, date, datetime, timedelta

import pytest
from django.core import mail
from django.urls import reverse

from accounts import letterboxd_sync as sync
from accounts import mail_sync
from accounts.models import Goal, LetterboxdConnection, SyncNotice, UserFilm
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
    UserFactory,
)
from tests.test_letterboxd_sync import feed, item

NOW = datetime(2026, 12, 9, 15, 0, tzinfo=UTC)


def canon_coll(n, name="Alpha"):
    c = CollectionFactory(
        lens=LensFactory(slug="movements", name="Movements"), name=name
    )
    films = [
        CollectionFilmFactory(
            collection=c, film=FilmFactory(release_date=date(1960 + i, 1, 1))
        ).film
        for i in range(n)
    ]
    return c, films


@pytest.mark.django_db
class TestNotify:
    def test_nothing_without_films_or_a_rise(self):
        user = UserFactory()
        mail_sync.notify(user, [], 1.0, 5.0, NOW)
        mail_sync.notify(user, [1], 5.0, 5.0, NOW)
        assert not SyncNotice.objects.exists() and mail.outbox == []

    def test_a_rise_brings_a_toast_and_an_email(self, settings):
        settings.SITE_URL = "https://cinebrats.com"
        user = UserFactory()
        c, films = canon_coll(3)
        Goal.objects.create(user=user, collection=c, slot=1)
        UserFilm.objects.create(user=user, film=films[0])
        mail_sync.notify(user, [films[0].pk], 1.0, 5.125, NOW)
        n = SyncNotice.objects.get(user=user)
        assert (n.films, round(n.points, 3)) == (1, 4.125)
        msg = mail.outbox[0]
        assert msg.subject == "Your score went up: +4.12"  # fmt_points, as everywhere
        html = msg.alternatives[0][0]
        assert (
            films[0].title in html and "Alpha</a>:" in html and "2 films to go" in html
        )
        assert "ref=email-sync" in html and "ref=email-goals" not in html
        assert f"{films[0].title}, from your Letterboxd." in html  # preheader
        assert "Watch next" in html and films[1].title in html
        assert "List-Unsubscribe" in msg.extra_headers
        user.refresh_from_db()
        assert user.sync_email_sent_at == NOW

    def test_a_finished_goal_points_to_its_badge(self):
        user = UserFactory()
        c, films = canon_coll(1)
        Goal.objects.create(user=user, collection=c, slot=1)
        UserFilm.objects.create(user=user, film=films[0])
        built = mail_sync.build(user, [films[0].pk], 3.0, 2.0)
        assert "finished." in built["html"] and "#badges" in built["html"]

    def test_one_email_a_day_while_the_toast_adds_up(self):
        user = UserFactory()
        mail_sync.notify(user, [1], 1.0, 2.0, NOW)
        mail_sync.notify(user, [2, 3], 2.0, 4.0, NOW + timedelta(hours=5))
        assert len(mail.outbox) == 1
        n = SyncNotice.objects.get(user=user)
        assert (n.films, n.points) == (3, 3.0)
        mail_sync.notify(user, [4], 4.0, 5.0, NOW + timedelta(hours=25))
        assert len(mail.outbox) == 2

    def test_the_opt_out_stops_the_email_not_the_toast(self):
        user = UserFactory(email_opt_out=True)
        mail_sync.notify(user, [1], 1.0, 2.0, NOW)
        assert mail.outbox == [] and SyncNotice.objects.filter(user=user).exists()


@pytest.mark.django_db
class TestFromTheSync:
    @pytest.fixture
    def feeds(self, monkeypatch):
        answers = {}
        monkeypatch.setattr(sync, "_get", lambda url: answers["someone"])
        return answers

    def test_a_scheduled_run_that_logs_a_canon_film_tells_the_member(self, feeds):
        _c, films = canon_coll(2)
        user = UserFactory()
        feeds["someone"] = feed(
            item("Old", 1960, films[0].tmdb_id, "Thu, 19 Nov 2026 10:00:00 +0000")
        )
        sync.connect(user, "someone")
        assert (
            mail.outbox == [] and not SyncNotice.objects.exists()
        )  # history, not news
        feeds["someone"] = feed(
            item("New", 1961, films[1].tmdb_id, "Sat, 21 Nov 2026 10:00:00 +0000")
        )
        conn = LetterboxdConnection.objects.get(user=user)
        sync.sync_connection(conn)
        assert len(mail.outbox) == 1
        assert mail.outbox[0].subject.startswith("Your score went up: +")
        assert SyncNotice.objects.get(user=user).films == 1

    def test_a_rerate_is_not_news(self, feeds):
        _c, films = canon_coll(1)
        user = UserFactory()
        feeds["someone"] = feed(
            item(
                "Old",
                1960,
                films[0].tmdb_id,
                "Thu, 19 Nov 2026 10:00:00 +0000",
                rating="2.0",
            )
        )
        sync.connect(user, "someone")
        feeds["someone"] = feed(
            item(
                "Old",
                1960,
                films[0].tmdb_id,
                "Sat, 21 Nov 2026 10:00:00 +0000",
                rating="5.0",
            )
        )
        sync.sync_connection(LetterboxdConnection.objects.get(user=user))
        assert mail.outbox == [] and not SyncNotice.objects.exists()

    def test_a_notification_failure_never_fails_the_sync(self, feeds, monkeypatch):
        _c, films = canon_coll(2)
        user = UserFactory()
        feeds["someone"] = feed(
            item("A", 1960, films[0].tmdb_id, "Thu, 19 Nov 2026 10:00:00 +0000")
        )
        sync.connect(user, "someone")
        feeds["someone"] = feed(
            item("B", 1961, films[1].tmdb_id, "Sat, 21 Nov 2026 10:00:00 +0000")
        )

        def broken(*a, **k):
            raise OSError("SMTP down")

        monkeypatch.setattr(mail_sync, "notify", broken)
        result = sync.sync_connection(LetterboxdConnection.objects.get(user=user))
        assert result.logged == [films[1].pk]


@pytest.mark.django_db
class TestTheToast:
    def test_it_shows_until_dismissed(self, client):
        user = UserFactory()
        SyncNotice.objects.create(user=user, films=3, points=4.125)
        client.force_login(user)
        page = client.get(reverse("account_settings")).content.decode()
        assert (
            "Synced 3 films from Letterboxd. +4.12." in page
        )  # the email's figure too
        n = SyncNotice.objects.get(user=user)
        client.post(reverse("letterboxd_notice_ack", args=[n.pk]))
        n.refresh_from_db()
        assert n.acknowledged_at is not None
        assert (
            "Synced 3 films"
            not in client.get(reverse("account_settings")).content.decode()
        )

    def test_only_its_owner_can_dismiss_it(self, client):
        n = SyncNotice.objects.create(user=UserFactory(), films=1, points=1.0)
        client.force_login(UserFactory())
        client.post(reverse("letterboxd_notice_ack", args=[n.pk]))
        n.refresh_from_db()
        assert n.acknowledged_at is None
