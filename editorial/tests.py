"""Editorial voting — the monthly-Poll model, poll-scoped voting, and the admin
poll management + community results modal."""

import datetime

from django.test import Client

from editorial.models import Nomination, Poll, Vote
from tests.factories import LensFactory, UserFactory

JULY = datetime.date(2026, 7, 1)
JUNE = datetime.date(2026, 6, 1)


def _client(user):
    c = Client()
    c.force_login(user)
    return c


def _nom(lens, name):
    return Nomination.objects.create(
        type=lens, name=name, short_description="One. Two."
    )


# ── model ───────────────────────────────────────────────────────────────────


def test_current_returns_latest_open_poll(db):
    LensFactory()
    Poll.objects.create(month=JUNE, status=Poll.Status.CLOSED)
    p = Poll.objects.create(month=JULY, status=Poll.Status.OPEN)
    assert Poll.current() == p
    p.status = Poll.Status.CLOSED
    p.save()
    assert Poll.current() is None


def test_nomination_belongs_to_many_polls(db):
    lens = LensFactory()
    nom = _nom(lens, "German Expressionism")
    june = Poll.objects.create(month=JUNE, status=Poll.Status.CLOSED)
    july = Poll.objects.create(month=JULY, status=Poll.Status.OPEN)
    june.nominations.add(nom)
    july.nominations.add(nom)  # same nomination, two months — the one-to-many
    assert set(nom.polls.all()) == {june, july}


def test_results_pick_top_voted_per_lens_scoped_to_poll(db):
    lens = LensFactory(slug="movements", name="Movements")
    a, b = _nom(lens, "A"), _nom(lens, "B")
    june = Poll.objects.create(month=JUNE, status=Poll.Status.CLOSED)
    july = Poll.objects.create(month=JULY, status=Poll.Status.OPEN)
    for p in (june, july):
        p.nominations.add(a, b)
    # In June, B wins; a vote in July for A must NOT count toward June's result.
    for poll, nom in [(june, b), (june, b), (july, a)]:
        Vote.objects.create(
            user=UserFactory(),
            nomination=nom,
            type=lens,
            poll=poll,
            month_start=poll.month,
        )
    june_results = june.results()
    assert june_results[0]["nomination"] == b and june_results[0]["nvotes"] == 2


# ── voting flow (poll-scoped) ────────────────────────────────────────────────


def test_vote_requires_open_poll_and_ballot_membership(db):
    lens = LensFactory()
    nom = _nom(lens, "X")
    u = UserFactory()

    # No open poll → rejected.
    r = _client(u).post(
        "/community/vote/",
        {"nomination": nom.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert r.status_code == 200 and not Vote.objects.exists()

    poll = Poll.objects.create(month=JULY, status=Poll.Status.OPEN)
    # Open poll but nomination not on the ballot → still rejected.
    _client(u).post(
        "/community/vote/",
        {"nomination": nom.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert not Vote.objects.exists()

    # On the ballot → recorded, scoped to the poll.
    poll.nominations.add(nom)
    _client(u).post(
        "/community/vote/",
        {"nomination": nom.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    v = Vote.objects.get(user=u)
    assert v.poll_id == poll.id and v.month_start == JULY


def test_one_vote_per_type_per_poll(db):
    lens = LensFactory()
    a, b = _nom(lens, "A"), _nom(lens, "B")
    poll = Poll.objects.create(month=JULY, status=Poll.Status.OPEN)
    poll.nominations.add(a, b)
    u = UserFactory()
    _client(u).post(
        "/community/vote/", {"nomination": a.id}, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
    )
    _client(u).post(
        "/community/vote/", {"nomination": b.id}, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
    )
    # Second vote in the same Lens/poll is blocked by the unique constraint.
    assert Vote.objects.filter(user=u, poll=poll).count() == 1


def test_revoke_is_scoped_to_the_open_poll(db):
    lens = LensFactory()
    nom = _nom(lens, "X")
    poll = Poll.objects.create(month=JULY, status=Poll.Status.OPEN)
    poll.nominations.add(nom)
    u = UserFactory()
    _client(u).post(
        "/community/vote/",
        {"nomination": nom.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert Vote.objects.filter(user=u).exists()
    _client(u).post(
        "/community/vote/revoke/",
        {"nomination": nom.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert not Vote.objects.filter(user=u).exists()


def test_panel_shows_current_poll_and_past_results(db):
    lens = LensFactory(slug="lists", name="Lists")
    nom = _nom(lens, "Sight & Sound")
    open_poll = Poll.objects.create(month=JULY, status=Poll.Status.OPEN)
    open_poll.nominations.add(nom)
    past = Poll.objects.create(month=JUNE, status=Poll.Status.CLOSED)
    past.nominations.add(nom)
    Vote.objects.create(
        user=UserFactory(), nomination=nom, type=lens, poll=past, month_start=JUNE
    )
    from editorial.services import voting_panel

    ctx = voting_panel(UserFactory())
    assert ctx["voting_month"] == "July 2026"
    assert ctx["any_open"] is True
    assert ctx["has_past_results"] is True
    assert ctx["past_polls"][0]["label"] == "June 2026"


# ── admin (inside the Nominations node) ──────────────────────────────────────


def test_admin_create_poll_snaps_month_and_attaches(staff_client, db):
    lens = LensFactory()
    nom = _nom(lens, "X")
    r = staff_client.post(
        "/admin/polls/new/",
        {"month": "2026-08-15", "status": "open", "nominations": [nom.id]},
    )
    assert r.status_code == 302
    poll = Poll.objects.get()
    assert poll.month == datetime.date(2026, 8, 1)  # snapped to the 1st
    assert list(poll.nominations.all()) == [nom]


def test_admin_open_closes_other_open_polls(staff_client, db):
    LensFactory()
    a = Poll.objects.create(month=JUNE, status=Poll.Status.OPEN)
    b = Poll.objects.create(month=JULY, status=Poll.Status.CLOSED)
    staff_client.post(f"/admin/polls/{b.pk}/toggle/")  # open B
    a.refresh_from_db()
    b.refresh_from_db()
    assert b.status == Poll.Status.OPEN and a.status == Poll.Status.CLOSED


def test_admin_poll_results_renders_and_delete_removes(staff_client, db):
    """The admin poll results page renders a closed round's winners, and delete
    removes the poll (its votes cascade)."""
    lens = LensFactory(slug="lists", name="Lists")
    nom = _nom(lens, "Sight & Sound")
    poll = Poll.objects.create(month=JULY, status=Poll.Status.CLOSED)
    poll.nominations.add(nom)
    Vote.objects.create(
        user=UserFactory(), nomination=nom, type=lens, poll=poll, month_start=JULY
    )
    assert staff_client.get(f"/admin/polls/{poll.pk}/results/").status_code == 200
    r = staff_client.post(f"/admin/polls/{poll.pk}/delete/")
    assert r.status_code == 302
    assert not Poll.objects.filter(pk=poll.pk).exists()
    assert not Vote.objects.filter(poll_id=poll.pk).exists()


def test_admin_nomination_form_has_no_status(staff_client, db):
    lens = LensFactory()
    # Creating a nomination no longer needs/accepts a status.
    r = staff_client.post(
        f"/admin/nominations/new/?type={lens.pk}",
        {"type": lens.pk, "name": "New Nom", "short_description": "A. B.", "url": ""},
    )
    assert r.status_code == 302
    nom = Nomination.objects.get(name="New Nom")
    assert not hasattr(nom, "status")
    # the poll-results + nominations pages render
    assert staff_client.get("/admin/nominations/").status_code == 200
