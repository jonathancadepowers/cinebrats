"""The goals email every two weeks (accounts.mail_goals + send_goal_emails +
the one-click unsubscribe)."""

from datetime import UTC, date, datetime, timedelta
from io import StringIO

import pytest
from django.core import mail
from django.core.management import call_command
from django.urls import reverse

from accounts import mail_goals
from accounts.models import Goal, LetterboxdConnection, UserFilm
from catalog.models import WatchGuide
from ops.models import InfraNotification, Log
from tests.factories import (
    CollectionFactory,
    CollectionFilmFactory,
    FilmFactory,
    LensFactory,
    UserFactory,
)
from tracking.models import TrackerEvent

NOW = datetime(2026, 12, 9, 14, 10, tzinfo=UTC)


@pytest.fixture
def at_send_hour(time_machine):
    time_machine.move_to(NOW, tick=False)
    return NOW


def coll(n, name=None, year=1960):
    c = CollectionFactory(lens=LensFactory(slug="movements", name="Movements"))
    if name:
        c.name = name
        c.save(update_fields=["name"])
    films = [
        CollectionFilmFactory(
            collection=c, film=FilmFactory(release_date=date(year + i, 1, 1))
        ).film
        for i in range(n)
    ]
    return c, films


def goal(user, c, slot, when=None):
    g = Goal.objects.create(user=user, collection=c, slot=slot)
    if when:
        Goal.objects.filter(pk=g.pk).update(created_at=when)
    return g


def saw(user, films):
    for f in films:
        UserFilm.objects.create(user=user, film=f)


@pytest.mark.django_db
class TestWhoIsDue:
    def test_two_weeks_after_the_first_goal_then_every_two_weeks(self):
        user = UserFactory()
        goal(user, coll(3)[0], 1, when=NOW - timedelta(days=13))
        assert not mail_goals.due(user, NOW)
        assert mail_goals.due(user, NOW + timedelta(days=1))
        user.goal_email_sent_at = NOW
        assert not mail_goals.due(user, NOW + timedelta(days=13))
        assert mail_goals.due(user, NOW + timedelta(days=14))

    def test_the_first_counts_from_connecting_letterboxd(self):
        user = UserFactory()
        goal(user, coll(3)[0], 1, when=NOW - timedelta(days=30))
        LetterboxdConnection.objects.create(
            user=user, username="x", connected_at=NOW - timedelta(days=3)
        )
        # Connecting (or importing) starts the clock, not the goal.
        assert not mail_goals.due(user, NOW)
        assert mail_goals.due(user, NOW + timedelta(days=11))

    def test_never_without_goals_an_address_or_consent(self):
        none = UserFactory()
        assert not mail_goals.due(none, NOW)
        out = UserFactory(email_opt_out=True)
        goal(out, coll(2)[0], 1, when=NOW - timedelta(days=30))
        assert not mail_goals.due(out, NOW)


@pytest.mark.django_db
class TestWhatItSays:
    def test_one_film_from_each_goal_the_most_valuable_unseen(self):
        user = UserFactory()
        a, fa = coll(3, "Alpha")
        b, fb = coll(3, "Beta", year=1980)
        CollectionFilmFactory(collection=coll(1)[0], film=fb[2])  # in two: worth more
        goal(user, a, 1)
        goal(user, b, 2)
        saw(user, fa[:1])
        built = mail_goals.build(user)
        titles = [f["title"] for f in built["films"]]
        # One from each goal, then the top goal fills the third.
        assert titles == [fa[1].title, fb[2].title, fa[2].title]
        assert built["films"][1]["goal"] == "Beta"

    def test_the_subject_names_a_goal_that_is_nearly_done(self):
        user = UserFactory()
        a, fa = coll(5, "Alpha")
        goal(user, a, 1)
        assert mail_goals.build(user)["subject"] == "Three films for the next two weeks"
        saw(user, fa[:3])
        assert (
            mail_goals.build(user)["subject"] == "You're 2 films from finishing Alpha"
        )
        saw(user, fa[3:4])
        assert mail_goals.build(user)["subject"] == "You're 1 film from finishing Alpha"

    def test_every_site_link_is_credited_and_the_guide_line_is_plain(self, settings):
        settings.SITE_URL = "https://cinebrats.com"
        user = UserFactory()
        a, fa = coll(2)
        goal(user, a, 1)
        point = {"lead": "It [[matters]] still.", "text": "Because."}
        WatchGuide.objects.create(film=fa[0], case=[point] * 5, briefing=[point] * 5)
        built = mail_goals.build(user)
        f = built["films"][0]
        assert f["line"] == "It matters still."
        assert (
            f["guide_url"]
            == f"https://cinebrats.com/f/{fa[0].tmdb_id}/?ref=email-goals"
        )
        assert "/settings/?ref=email-goals#nit-picky" in built["html"]
        for url in ("/c/", "/email/unsubscribe/"):
            assert url in built["html"]
        assert built["html"].count("ref=email-goals") >= 6
        assert (
            "You get this every two weeks because you set goals on CineBrats."
            in built["html"]
        )
        assert "Hi " + user.profile_slug in built["text"]

    def test_the_score_line_gives_context_then_says_how_far_it_moved(self):
        user = UserFactory()

        def said(score):
            p = mail_goals._score_line(user, score, 13, 51)
            return p["before"] + p["num"] + p["after"]

        assert said(10.63) == (
            "Your Cinephilia Score is 10.63, with 13 of your 51 films in the canon."
        )
        user.goal_email_score = 10.0
        assert said(12.5).endswith("up 2.50 since the last email.")
        assert said(9.0).endswith("down 1.00 since the last email.")
        assert said(10.0).endswith("where it was two weeks ago.")

    def test_the_preheader_footer_and_links_back(self, settings):
        settings.SITE_URL = "https://cinebrats.com"
        user = UserFactory()
        a, fa = coll(3, "Alpha")
        goal(user, a, 1)
        built = mail_goals.build(user)
        html = built["html"]
        titles = [f.title for f in fa]
        assert (
            f"{titles[0]}, {titles[1]} and {titles[2]}, picked from your goals." in html
        )
        assert f"You&rsquo;re receiving this at {user.email}." in html
        page = f"https://cinebrats.com/{user.profile_slug}/?ref=email-goals#canon"
        assert (
            f'href="{page}" style="color:#1a1712;font-weight:700;"' in html
        )  # the score
        assert (
            f'<a href="{page}" style="color:#6b665c;text-decoration:none;">Your goals'
            in html
        )

    def test_no_stutter_when_the_goal_is_the_directors_own(self):
        assert mail_goals._own_collection(
            "Paul Thomas Anderson", "Paul Thomas Anderson"
        )
        assert mail_goals._own_collection("The Coens", "") is False
        assert (
            mail_goals._own_collection("Joel and Ethan Coen", "Joel Coen & Ethan Coen")
            is False
        )
        assert mail_goals._own_collection("Alpha", "Someone Else") is False

    def test_finished_everything_once_then_not_until_a_new_goal(self, at_send_hour):
        user = UserFactory()
        a, fa = coll(2, "Alpha")
        later, _ = coll(2)  # in the canon from the start; set as a goal later
        goal(user, a, 1, when=NOW - timedelta(days=30))
        saw(user, fa)
        built = mail_goals.build(user)
        assert (
            built["kind"] == "finished"
            and built["subject"] == "You finished everything"
        )
        mail_goals.send(user, built, NOW)
        assert mail_goals.build(user) is None
        goal(user, later, 2, when=NOW + timedelta(days=1))
        assert mail_goals.build(user)["kind"] == "films"


@pytest.mark.django_db
class TestSending:
    def test_it_sends_records_and_tracks(self, at_send_hour):
        user = UserFactory()
        a, _ = coll(3, "Alpha")
        goal(user, a, 1)
        mail_goals.send(user, mail_goals.build(user), NOW)
        msg = mail.outbox[0]
        assert msg.to == [user.email]
        assert (
            msg.extra_headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
        )
        assert "/email/unsubscribe/" in msg.extra_headers["List-Unsubscribe"]
        assert msg.alternatives[0][1] == "text/html"
        user.refresh_from_db()
        assert user.goal_email_sent_at == NOW and user.goal_email_score is not None
        ev = TrackerEvent.objects.get(user=user, source="goal_email")
        assert "three films" in ev.message and "<b>" in ev.message


@pytest.mark.django_db
class TestUnsubscribing:
    def test_opening_the_link_asks_and_one_button_unsubscribes(self, client):
        user = UserFactory()
        url = reverse("email_unsubscribe", args=[mail_goals.unsubscribe_token(user)])
        page = client.get(url).content.decode()
        user.refresh_from_db()
        assert user.email_opt_out is False  # a scanner opening the link changes nothing
        assert f'action="{url}"' in page and ">Unsubscribe</button>" in page
        r = client.post(url)
        assert r.status_code == 200 and "unsubscribed" in r.content.decode()
        user.refresh_from_db()
        assert user.email_opt_out is True

    def test_a_mail_clients_one_click_post(self):
        from django.test import Client

        user = UserFactory()
        url = reverse("email_unsubscribe", args=[mail_goals.unsubscribe_token(user)])
        assert Client(enforce_csrf_checks=True).post(url).status_code == 200
        user.refresh_from_db()
        assert user.email_opt_out is True

    def test_a_forged_token_is_not_found(self, client):
        user = UserFactory()
        assert client.get(f"/email/unsubscribe/{user.pk}:forged/").status_code == 404
        user.refresh_from_db()
        assert user.email_opt_out is False

    def test_resubscribe_and_the_settings_switch(self, client):
        user = UserFactory(email_opt_out=True)
        token = mail_goals.unsubscribe_token(user)
        client.post(reverse("email_resubscribe", args=[token]))
        user.refresh_from_db()
        assert user.email_opt_out is False
        client.force_login(user)
        client.post(reverse("account_settings"), {"form": "goal_emails"})
        user.refresh_from_db()
        assert user.email_opt_out is True
        page = client.get(reverse("account_settings")).content.decode()
        assert "Emails from CineBrats" in page


@pytest.mark.django_db
class TestTheJob:
    def run(self, *args):
        out = StringIO()
        call_command("send_goal_emails", *args, stdout=out, stderr=StringIO())
        return out.getvalue()

    def member(self, days=20):
        user = UserFactory()
        goal(user, coll(3)[0], 1, when=NOW - timedelta(days=days))
        return user

    def test_only_in_the_send_hour(self, time_machine):
        time_machine.move_to(NOW.replace(hour=9), tick=False)
        self.member()
        out = self.run()
        assert "Outside" in out and mail.outbox == []

    def test_it_sends_to_whoever_is_due(self, at_send_hour):
        due, early = self.member(), self.member(days=5)
        out = self.run()
        assert "GOAL_EMAILS_SENT=1" in out
        assert [m.to for m in mail.outbox] == [[due.email]]
        early.refresh_from_db()
        assert early.goal_email_sent_at is None
        assert Log.objects.get(source="send_goal_emails").result == "success"
        assert "GOAL_EMAILS_SENT=0" in self.run()  # not again today

    def test_named_members_now_and_a_dry_run(self, time_machine, tmp_path):
        time_machine.move_to(NOW.replace(hour=9), tick=False)
        user = self.member(days=1)
        out = self.run("--user", str(user.pk), "--dry-run", "--html-dir", str(tmp_path))
        assert mail.outbox == [] and "would send" in out
        assert (tmp_path / f"goals-email-{user.pk}.html").exists()
        self.run("--user", str(user.pk))
        assert len(mail.outbox) == 1

    def test_a_failed_send_is_counted_and_alerted(self, at_send_hour, monkeypatch):
        user = self.member()

        def broken(*a, **k):
            raise OSError("SMTP down")

        monkeypatch.setattr(mail_goals, "send", broken)
        out = self.run()
        assert "GOAL_EMAILS_FAILED=1" in out
        user.refresh_from_db()
        assert user.goal_email_sent_at is None  # tried again next run
        assert InfraNotification.objects.filter(source="send_goal_emails").count() == 1


def test_the_credit_goes_before_a_fragment(settings):
    settings.SITE_URL = "https://cinebrats.com"
    assert mail_goals.site_link("/riley/#canon") == (
        "https://cinebrats.com/riley/?ref=email-goals#canon"
    )
    assert (
        mail_goals.site_link("/x/?a=1")
        == "https://cinebrats.com/x/?a=1&ref=email-goals"
    )
