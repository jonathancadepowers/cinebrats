"""The score-moved notification (accounts.mail_sync): after a scheduled
Letterboxd sync logs films and raises the score, a toast on the next visit
and, at most once a day, an email."""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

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


@pytest.fixture(autouse=True)
def shipped_weights(db):
    """The shipped weights (base_z = 0: only the canon scores). The test DB
    still carries the legacy base_z = 1.0 row, under which a film in no
    collection is worth 1.00 (see tests/test_logger_single.py)."""
    from django.core.cache import cache

    from scoring.models import ScoringWeightsVersion

    cache.clear()
    ScoringWeightsVersion.objects.all().delete()
    ScoringWeightsVersion.current()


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


def gains(films=None, bonuses=None):
    return mail_sync.Gains(
        films={k: Decimal(str(v)) for k, v in (films or {}).items()},
        bonuses={k: Decimal(str(v)) for k, v in (bonuses or {}).items()},
    )


def figures(html):
    """The "up X" the score line prints, and the +points of every line listed."""
    up = re.search(r", up ([0-9,]+\.[0-9]{2})\.", html).group(1)
    lines = re.findall(r"white-space:nowrap;\">\+([0-9,]+\.[0-9]{2})</td>", html)
    return Decimal(up.replace(",", "")), [Decimal(x.replace(",", "")) for x in lines]


@pytest.mark.django_db
class TestNotify:
    def test_nothing_without_films_or_a_rise(self):
        user = UserFactory()
        mail_sync.notify(user, [], gains({1: 4}), 5.0, NOW)
        mail_sync.notify(user, [1], gains({1: 0}), 5.0, NOW)
        assert not SyncNotice.objects.exists() and mail.outbox == []

    def test_a_rise_brings_a_toast_and_an_email(self, settings):
        settings.SITE_URL = "https://cinebrats.com"
        user = UserFactory()
        c, films = canon_coll(3)
        Goal.objects.create(user=user, collection=c, slot=1)
        UserFilm.objects.create(user=user, film=films[0])
        mail_sync.notify(user, [films[0].pk], gains({films[0].pk: 4.12}), 5.12, NOW)
        n = SyncNotice.objects.get(user=user)
        assert (n.films, n.points) == (1, 4.12)
        msg = mail.outbox[0]
        assert msg.subject == "Your score went up: +4.12"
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

    def test_only_films_that_scored_are_listed_and_the_lines_add_up(self):
        user = UserFactory()
        c, films = canon_coll(2)
        loose = FilmFactory(title="Anaconda")
        g = gains({films[0].pk: "2.21", loose.pk: "0.00"}, {c.pk: "1.10"})
        built = mail_sync.build(user, [films[0].pk, loose.pk], g, 9.0)
        html = built["html"]
        assert "Anaconda" not in html
        assert "and 1 more film logged" in html
        assert "Finished <b>Alpha</b>" in html
        up, lines = figures(html)
        assert up == sum(lines) == Decimal("3.31")
        assert built["subject"] == "Your score went up: +3.31"

    def test_a_finished_goal_points_to_its_badge(self):
        user = UserFactory()
        c, films = canon_coll(1)
        Goal.objects.create(user=user, collection=c, slot=1)
        UserFilm.objects.create(user=user, film=films[0])
        built = mail_sync.build(user, [films[0].pk], gains({films[0].pk: 2}), 3.0)
        assert "finished." in built["html"] and "#badges" in built["html"]

    def test_one_email_a_day_while_the_toast_adds_up(self):
        user = UserFactory()
        mail_sync.notify(user, [1], gains({1: 1}), 2.0, NOW)
        mail_sync.notify(
            user, [2, 3], gains({2: 1, 3: 1}), 4.0, NOW + timedelta(hours=5)
        )
        assert len(mail.outbox) == 1
        n = SyncNotice.objects.get(user=user)
        assert (n.films, n.points) == (3, 3.0)
        mail_sync.notify(user, [4], gains({4: 1}), 5.0, NOW + timedelta(hours=25))
        assert len(mail.outbox) == 2

    def test_the_opt_out_stops_the_email_not_the_toast(self):
        user = UserFactory(email_opt_out=True)
        mail_sync.notify(user, [1], gains({1: 1}), 2.0, NOW)
        assert mail.outbox == [] and SyncNotice.objects.filter(user=user).exists()

    def test_lines_are_rounded_before_they_are_summed(self):
        g = gains({1: "1.004", 2: "1.004", 3: "1.004"})
        assert g.total == Decimal("3.00")  # what three lines of 1.00 add up to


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

    def test_the_email_adds_up_to_the_ledger(self, feeds):
        c, films = canon_coll(2)
        loose = FilmFactory(title="Not In The Canon")
        user = UserFactory()
        Goal.objects.create(user=user, collection=c, slot=1)
        feeds["someone"] = feed(
            item("A", 1960, films[0].tmdb_id, "Thu, 19 Nov 2026 10:00:00 +0000")
        )
        sync.connect(user, "someone")
        feeds["someone"] = feed(
            item("B", 1961, films[1].tmdb_id, "Sat, 21 Nov 2026 10:00:00 +0000"),
            item("C", 1999, loose.tmdb_id, "Sat, 21 Nov 2026 11:00:00 +0000"),
        )
        sync.sync_connection(LetterboxdConnection.objects.get(user=user))
        html = mail.outbox[0].alternatives[0][0]
        up, lines = figures(html)
        assert up == sum(lines) > 0
        assert "Finished <b>Alpha</b>" in html  # the completion bonus is a line too
        assert "Not In The Canon" not in html and "and 1 more film logged" in html
        assert SyncNotice.objects.get(user=user).points == float(up)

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
