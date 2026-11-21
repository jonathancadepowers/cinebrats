"""The Letterboxd sync (accounts.letterboxd_sync + the sync_letterboxd job +
the /settings connect box): a member's public diary feed, read once a day, its
new entries logged through the ordinary scoring write path."""

import json
from datetime import UTC, date, datetime, timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import reverse

from accounts import letterboxd_sync as sync
from accounts.models import LetterboxdConnection, LetterboxdImport, UserFilm
from ops.models import Faq, InfraNotification, Log
from scoring.models import ScoreEventItem
from tests.factories import CollectionFilmFactory, FilmFactory, UserFactory
from tracking.models import TrackerEvent

NOW = datetime(2026, 11, 21, 15, 0, tzinfo=UTC)


def item(title, year, tmdb, pub, *, rating="4.0", watched="2026-11-20"):
    rating_tag = (
        f"<letterboxd:memberRating>{rating}</letterboxd:memberRating>" if rating else ""
    )
    tmdb_tag = f"<tmdb:movieId>{tmdb}</tmdb:movieId>" if tmdb else ""
    return f"""<item><title>{title}, {year}</title>
      <guid isPermaLink="false">letterboxd-watch-{abs(hash(title)) % 10**9}</guid>
      <pubDate>{pub}</pubDate>
      <letterboxd:watchedDate>{watched}</letterboxd:watchedDate>
      <letterboxd:rewatch>No</letterboxd:rewatch>
      <letterboxd:filmTitle>{title}</letterboxd:filmTitle>
      <letterboxd:filmYear>{year}</letterboxd:filmYear>
      {rating_tag}{tmdb_tag}
      <description>x</description></item>"""


LIST_ITEM = """<item><title>My favourite westerns</title>
  <guid isPermaLink="false">letterboxd-list-123</guid>
  <pubDate>Sat, 21 Nov 2026 09:00:00 +0000</pubDate><description>a list</description></item>"""


def feed(*items):
    body = "".join(items)
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<rss version="2.0" xmlns:letterboxd="https://letterboxd.com" '
        'xmlns:tmdb="https://themoviedb.org"><channel><title>Letterboxd</title>'
        f"{body}</channel></rss>"
    ).encode()


@pytest.fixture
def fetches(monkeypatch):
    """Answers ``_get`` from a dict of username -> bytes or exception, and
    records every URL asked for."""
    answers, calls = {}, []

    def fake(url):
        calls.append(url)
        name = url.split("letterboxd.com/")[1].split("/")[0]
        a = answers.get(name, sync.FeedNotFoundError("HTTP 404"))
        if isinstance(a, Exception):
            raise a
        return a

    monkeypatch.setattr(sync, "_get", fake)
    return answers, calls


@pytest.fixture
def no_tmdb(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("TMDB must not be called for a film we hold")

    monkeypatch.setattr(sync, "sync_film", boom)
    monkeypatch.setattr(sync, "resolve_film", lambda title, year: None)


@pytest.fixture
def pings(monkeypatch):
    sent = []
    import webhooks.delivery as delivery

    monkeypatch.setattr(
        delivery, "fire_film_logged", lambda user, film, rating: sent.append(film.pk)
    )
    return sent


class TestParsing:
    def test_reads_the_film_entries_and_skips_the_rest(self):
        body = feed(
            item("Black Bag", 2025, 1233575, "Sat, 21 Nov 2026 10:23:43 +1300"),
            LIST_ITEM,
            item("Rocky", 1976, 1366, "Fri, 20 Nov 2026 11:56:54 +1300", rating=""),
        )
        a, b = sync.parse_feed(body)
        assert (a.title, a.year, a.tmdb_id, a.rating, a.watched) == (
            "Black Bag",
            2025,
            1233575,
            4.0,
            date(2026, 11, 20),
        )
        assert a.published == datetime(2026, 11, 20, 21, 23, 43, tzinfo=UTC)
        assert b.rating is None

    def test_refuses_a_document_type_and_anything_not_a_feed(self):
        with pytest.raises(sync.FeedError):
            sync.parse_feed(
                b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><rss/>'
            )
        with pytest.raises(sync.FeedError):
            sync.parse_feed(b"<html><body>nope</body></html>")
        with pytest.raises(sync.FeedError):
            sync.parse_feed(b"not xml at all")

    @pytest.mark.parametrize(
        ("raw", "want"),
        [
            ("SomeOne_1", "someone_1"),
            ("@someone", "someone"),
            ("https://letterboxd.com/someone/films/", "someone"),
            ("letterboxd.com/someone", "someone"),
            ("", ""),
            ("not a name", ""),
            ("x" * 61, ""),
        ],
    )
    def test_usernames(self, raw, want):
        assert sync.normalize_username(raw) == want

    def test_the_request_names_the_site(self):
        assert "cinebrats.com" in sync.USER_AGENT
        assert sync.TIMEOUT == 15


@pytest.mark.django_db
class TestConnect:
    def test_an_unknown_account(self, fetches):
        with pytest.raises(sync.ConnectError, match="can't find"):
            sync.connect(UserFactory(), "nobody")
        assert not LetterboxdConnection.objects.exists()

    def test_a_feed_with_no_films_is_not_an_account_we_can_use(self, fetches):
        answers, _ = fetches
        answers["quiet"] = feed(LIST_ITEM)
        with pytest.raises(sync.ConnectError, match="can't find"):
            sync.connect(UserFactory(), "quiet")

    def test_letterboxd_down(self, fetches):
        answers, _ = fetches
        answers["someone"] = sync.FeedError("HTTP 503")
        with pytest.raises(sync.ConnectError, match="couldn't reach"):
            sync.connect(UserFactory(), "someone")

    def test_a_bad_username_is_never_fetched(self, fetches):
        _, calls = fetches
        with pytest.raises(sync.ConnectError):
            sync.connect(UserFactory(), "../../admin")
        assert calls == []

    def test_the_first_sync_logs_the_whole_feed_from_one_read(
        self, fetches, no_tmdb, pings
    ):
        answers, calls = fetches
        canon = FilmFactory(tmdb_id=1366)
        CollectionFilmFactory(film=canon)
        other = FilmFactory(tmdb_id=1233575)
        answers["someone"] = feed(
            item("Black Bag", 2025, 1233575, "Sat, 21 Nov 2026 10:00:00 +0000"),
            item(
                "Rocky",
                1976,
                1366,
                "Fri, 20 Nov 2026 10:00:00 +0000",
                rating="3.5",
                watched="2026-11-19",
            ),
        )
        user = UserFactory()
        conn, result = sync.connect(user, "SomeOne")
        assert calls == ["https://letterboxd.com/someone/rss/"]
        assert conn.username == "someone"
        assert sorted(result.logged) == sorted([canon.pk, other.pk])
        rocky = UserFilm.objects.get(user=user, film=canon)
        assert (float(rocky.rating), rocky.watch_date) == (0.7, date(2026, 11, 19))
        assert ScoreEventItem.objects.filter(
            user=user, event__film=canon
        ).exists()  # ledger
        conn.refresh_from_db()
        assert conn.films_synced == 2
        assert conn.last_entry_at == datetime(2026, 11, 21, 10, 0, tzinfo=UTC)
        assert conn.last_synced_at is not None
        assert sorted(conn.last_run_film_ids) == sorted([canon.pk, other.pk])
        assert TrackerEvent.objects.filter(
            user=user, source="letterboxd_synced", subject_id=canon.pk
        ).exists()
        assert pings == []  # a first sync is history, not news

    def test_out_of_time_leaves_the_rest_for_the_next_hourly_run(
        self, fetches, no_tmdb, monkeypatch
    ):
        answers, _ = fetches
        FilmFactory(tmdb_id=1)
        FilmFactory(tmdb_id=2)
        answers["someone"] = feed(
            item("B", 2001, 2, "Sat, 21 Nov 2026 10:00:00 +0000"),
            item("A", 2000, 1, "Fri, 20 Nov 2026 10:00:00 +0000"),
        )
        monkeypatch.setattr(sync, "CONNECT_BUDGET_SECONDS", -1)
        conn, result = sync.connect(UserFactory(), "someone")
        assert result.complete is False and result.logged == []
        conn.refresh_from_db()
        assert conn.last_synced_at is None and conn.last_entry_at is None

    def test_the_members_rating_map_is_used(self, fetches, no_tmdb):
        answers, _ = fetches
        film = FilmFactory(tmdb_id=7)
        user = UserFactory()
        mapping = dict.fromkeys(sync.DEFAULT_RATING_MAP, 0.1)
        mapping["4.0"] = 0.95
        LetterboxdImport.objects.create(user=user, rating_map=mapping)
        answers["someone"] = feed(item("F", 1999, 7, "Sat, 21 Nov 2026 10:00:00 +0000"))
        sync.connect(user, "someone")
        assert float(UserFilm.objects.get(user=user, film=film).rating) == 0.95

    def test_a_film_with_no_match_is_counted_and_skipped(self, fetches, no_tmdb):
        answers, _ = fetches
        answers["someone"] = feed(
            item("Unknown", 1950, None, "Sat, 21 Nov 2026 10:00:00 +0000")
        )
        conn, result = sync.connect(UserFactory(), "someone")
        assert result.unresolved == 1 and result.logged == []
        assert conn.last_entry_at is not None  # it does not block the feed

    def test_a_film_we_do_not_hold_comes_in_through_tmdb(self, fetches, monkeypatch):
        answers, _ = fetches
        made = []

        def fake_sync(tmdb_id):
            film = FilmFactory(tmdb_id=tmdb_id)
            made.append(tmdb_id)
            return film, True

        monkeypatch.setattr(sync, "sync_film", fake_sync)
        answers["someone"] = feed(
            item("New", 2026, 4242, "Sat, 21 Nov 2026 10:00:00 +0000")
        )
        user = UserFactory()
        sync.connect(user, "someone")
        assert made == [4242]
        assert UserFilm.objects.filter(user=user, film__tmdb_id=4242).exists()


@pytest.mark.django_db
class TestLaterRuns:
    def connected(self, answers, user, *items):
        answers["someone"] = feed(*items)
        return sync.connect(user, "someone")[0]

    def test_only_new_entries_and_a_new_rating_never_moves_the_date(
        self, fetches, no_tmdb, pings
    ):
        answers, _ = fetches
        old, again, new = (
            FilmFactory(tmdb_id=1),
            FilmFactory(tmdb_id=2),
            FilmFactory(tmdb_id=3),
        )
        user = UserFactory()
        conn = self.connected(
            answers,
            user,
            item("Old", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000", rating="2.0"),
            item(
                "Again",
                2001,
                2,
                "Thu, 19 Nov 2026 11:00:00 +0000",
                watched="2026-01-01",
            ),
        )
        UserFilm.objects.filter(user=user, film=old).update(rating=0.33)
        answers["someone"] = feed(
            item("New", 2002, 3, "Sat, 21 Nov 2026 10:00:00 +0000"),
            item("Again", 2001, 2, "Fri, 20 Nov 2026 10:00:00 +0000", rating="5.0"),
            item("Old", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000", rating="2.0"),
        )
        result = sync.sync_connection(conn)
        assert result.logged == [new.pk]
        assert result.rerated == 1
        assert (
            float(UserFilm.objects.get(user=user, film=old).rating) == 0.33
        )  # not newer
        again_row = UserFilm.objects.get(user=user, film=again)
        assert float(again_row.rating) == 1.0
        assert again_row.watch_date == date(2026, 1, 1)
        assert pings == [new.pk]  # an incremental sync pings webhooks
        conn.refresh_from_db()
        assert conn.last_run_film_ids == [new.pk] and conn.films_synced == 3

    def test_the_same_rating_changes_nothing(self, fetches, no_tmdb):
        answers, _ = fetches
        FilmFactory(tmdb_id=1)
        user = UserFactory()
        conn = self.connected(
            answers, user, item("A", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000")
        )
        answers["someone"] = feed(
            item("A", 2000, 1, "Fri, 20 Nov 2026 10:00:00 +0000"),
        )
        result = sync.sync_connection(conn)
        assert (result.logged, result.rerated, result.unchanged) == ([], 0, 1)

    def test_nothing_is_ever_unlogged(self, fetches, no_tmdb):
        answers, _ = fetches
        FilmFactory(tmdb_id=1)
        user = UserFactory()
        conn = self.connected(
            answers, user, item("A", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000")
        )
        answers["someone"] = feed()
        sync.sync_connection(conn)
        assert UserFilm.objects.filter(user=user).count() == 1

    def test_three_404s_in_a_row_break_it(self, fetches, no_tmdb):
        answers, calls = fetches
        FilmFactory(tmdb_id=1)
        conn = self.connected(
            answers,
            UserFactory(),
            item("A", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000"),
        )
        del answers["someone"]
        for _ in range(3):
            assert sync.sync_connection(conn) is None
        conn.refresh_from_db()
        assert conn.status == LetterboxdConnection.Status.BROKEN
        assert conn.not_found_runs == 3
        before = len(calls)
        assert sync.sync_connection(conn) is None
        assert len(calls) == before  # a broken row is never fetched

    def test_a_success_resets_the_404_count(self, fetches, no_tmdb):
        answers, _ = fetches
        FilmFactory(tmdb_id=1)
        good = feed(item("A", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000"))
        conn = self.connected(
            answers,
            UserFactory(),
            item("A", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000"),
        )
        del answers["someone"]
        sync.sync_connection(conn)
        sync.sync_connection(conn)
        answers["someone"] = good
        sync.sync_connection(conn)
        conn.refresh_from_db()
        assert (conn.not_found_runs, conn.status, conn.last_error) == (0, "active", "")

    def test_a_paused_row_is_left_alone(self, fetches):
        _, calls = fetches
        conn = LetterboxdConnection.objects.create(
            user=UserFactory(), username="someone", status="paused"
        )
        assert sync.sync_connection(conn) is None and calls == []

    def test_disconnect_keeps_the_films(self, fetches, no_tmdb):
        answers, _ = fetches
        FilmFactory(tmdb_id=1)
        user = UserFactory()
        self.connected(
            answers, user, item("A", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000")
        )
        sync.disconnect(user)
        assert not LetterboxdConnection.objects.exists()
        assert UserFilm.objects.filter(user=user).count() == 1


@pytest.mark.django_db
class TestTheJob:
    @pytest.fixture(autouse=True)
    def no_pause(self, monkeypatch):
        from accounts.management.commands import sync_letterboxd

        monkeypatch.setattr(sync_letterboxd, "PAUSE_SECONDS", 0)

    def run(self, *args):
        out = StringIO()
        call_command("sync_letterboxd", *args, stdout=out)
        return out.getvalue()

    def conn(self, name, synced=None, **kw):
        return LetterboxdConnection.objects.create(
            user=UserFactory(), username=name, last_synced_at=synced, **kw
        )

    def test_only_members_due_oldest_first(self, fetches, time_machine):
        time_machine.move_to(NOW, tick=False)
        answers, calls = fetches
        for name in ("fresh", "stale", "never", "older"):
            answers[name] = feed()
        self.conn("fresh", NOW - timedelta(hours=2))
        self.conn("stale", NOW - timedelta(hours=24))
        self.conn("older", NOW - timedelta(days=3))
        self.conn("never")
        self.conn("gone", NOW - timedelta(days=3), status="broken")
        out = self.run()
        assert [c.split("/")[3] for c in calls] == ["never", "older", "stale"]
        assert "LETTERBOXD_SYNCED=3" in out and "LETTERBOXD_FAILED=0" in out
        assert Log.objects.get(source="sync_letterboxd").result == "success"

    def test_the_limit(self, fetches):
        answers, calls = fetches
        for name in ("a", "b", "c"):
            answers[name] = feed()
            self.conn(name)
        self.run("--limit", "2")
        assert len(calls) == 2

    def test_dry_run_fetches_nothing(self, fetches):
        _, calls = fetches
        self.conn("a")
        out = self.run("--dry-run")
        assert calls == [] and "LETTERBOXD_DUE=1" in out

    def test_one_member_now(self, fetches, time_machine):
        time_machine.move_to(NOW, tick=False)
        answers, calls = fetches
        answers["a"] = feed()
        c = self.conn("a", NOW - timedelta(hours=1))
        self.conn("b")
        self.run("--user", str(c.user_id))
        assert calls == ["https://letterboxd.com/a/rss/"]

    def test_many_failures_raise_one_alert(self, fetches):
        answers, _ = fetches
        answers["ok"] = feed()
        for name in ("ok", "x", "y"):
            self.conn(name)
        out = self.run()
        assert "LETTERBOXD_FAILED=2" in out
        assert InfraNotification.objects.filter(source="sync_letterboxd").count() == 1
        assert Log.objects.get(source="sync_letterboxd").result == "warning"

    def test_a_failed_read_still_waits_a_day(self, fetches, time_machine):
        time_machine.move_to(NOW, tick=False)
        c = self.conn("x")
        self.run()
        c.refresh_from_db()
        assert c.last_synced_at == NOW and "404" in c.last_error

    def test_one_members_crash_does_not_stop_the_run(self, fetches, monkeypatch):
        answers, calls = fetches
        answers["a"] = feed()
        answers["b"] = feed()
        self.conn("a")
        self.conn("b")
        real = sync.apply_entries

        def flaky(conn, entries, **kw):
            if conn.username == "a":
                raise RuntimeError("boom")
            return real(conn, entries, **kw)

        monkeypatch.setattr(sync, "apply_entries", flaky)
        out = self.run()
        assert len(calls) == 2 and "LETTERBOXD_SYNCED=1" in out


@pytest.mark.django_db
class TestTheSettingsCard:
    def post(self, client, name, data=None, xhr=True):
        headers = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"} if xhr else {}
        return client.post(reverse(name), data or {}, **headers)

    def test_members_only(self, client):
        assert (
            self.post(client, "letterboxd_connect", {"username": "a"}).status_code
            == 302
        )

    def test_connect_and_disconnect(self, member_client, member, fetches, no_tmdb):
        answers, _ = fetches
        FilmFactory(tmdb_id=1)
        answers["someone"] = feed(item("A", 2000, 1, "Thu, 19 Nov 2026 10:00:00 +0000"))
        r = self.post(member_client, "letterboxd_connect", {"username": "someone"})
        body = json.loads(r.content)
        assert r.status_code == 200 and body["ok"] and body["logged"] == 1
        assert "Logged 1 film from your Letterboxd" in body["message"]
        page = member_client.get(reverse("account_settings")).content.decode()
        assert "Connected &middot;" in page and "letterboxd.com/someone/" in page
        assert "data-lbsync-off>" in page and "data-lbsync-form>" not in page
        r = self.post(member_client, "letterboxd_disconnect")
        assert json.loads(r.content)["ok"]
        assert not LetterboxdConnection.objects.filter(user=member).exists()

    def test_an_error_is_said(self, member_client, fetches):
        r = self.post(member_client, "letterboxd_connect", {"username": "nobody"})
        assert r.status_code == 400
        assert json.loads(r.content)["message"] == sync.NOT_FOUND

    def test_without_the_script(self, member_client, fetches):
        r = self.post(
            member_client, "letterboxd_connect", {"username": "nobody"}, xhr=False
        )
        assert r.status_code == 302 and r["Location"].endswith("#data-import")

    def test_tries_are_capped(self, member_client, fetches, settings):
        settings.CACHES = {
            "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
        }
        for _ in range(10):
            self.post(member_client, "letterboxd_connect", {"username": "nobody"})
        r = self.post(member_client, "letterboxd_connect", {"username": "nobody"})
        assert r.status_code == 429

    def test_the_card_offers_connect(self, member_client):
        page = member_client.get(reverse("account_settings")).content.decode()
        assert "data-lbsync-form>" in page and 'name="username"' in page

    def test_a_broken_feed_is_shown(self, member_client, member):
        LetterboxdConnection.objects.create(
            user=member, username="gone", status="broken"
        )
        page = member_client.get(reverse("account_settings")).content.decode()
        assert "Is it still public?" in page

    def test_the_events_are_counted(self, member_client):
        page = member_client.get(reverse("account_settings")).content.decode()
        assert "letterboxd_connected" in page and "letterboxd_disconnected" in page


class TestWhatTheToastSays:
    def test_a_feed_cut_short_says_the_rest_follows(self):
        from accounts.views import _synced_sentence

        done = sync.SyncResult(logged=[1, 2])
        assert (
            _synced_sentence(done) == "Connected. Logged 2 films from your Letterboxd."
        )
        short = sync.SyncResult(logged=[1], complete=False)
        assert _synced_sentence(short).endswith(
            "Logged 1 film from your Letterboxd, and the rest will follow within the hour."
        )
        assert "already here" in _synced_sentence(sync.SyncResult())


@pytest.mark.django_db
def test_the_privacy_entry_says_what_the_sync_reads():
    faq = Faq.objects.get(slug="what-data-does-cinebrats-collect-and-how-is-it-han")
    assert "we read your public diary feed about once a day" in faq.answer


@pytest.mark.django_db
def test_the_guide_explains_it():
    faq = Faq.objects.get(slug="letterboxd-sync")
    assert "public diary feed" in faq.answer and "Once a day" in faq.answer
    assert "Nothing is ever written to Letterboxd" in faq.answer
