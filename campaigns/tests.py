"""Tests for the campaigns app — focused on enactment (which writes to the canon
through ``scoring.mutations``) and staff-console access.
"""

from datetime import date, timedelta
from unittest import mock

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from campaigns.models import Campaign, CampaignReason, CampaignType, CampaignVote
from campaigns.services import EnactmentError, enact
from catalog.models import CollectionFilm
from scoring.models import ScoreEvent
from tests.factories import (
    CollectionFilmFactory,
    FilmFactory,
    UserFactory,
)


@pytest.fixture
def collection_with_two_films(db):
    cf1 = CollectionFilmFactory()
    collection = cf1.collection
    cf2 = CollectionFilmFactory(collection=collection)
    return collection, cf1.film, cf2.film


def test_directory_lists_active_ordered_by_deadline(db):
    """The Community campaigns directory surfaces only VOTING/PASSED campaigns,
    soonest-deadline first, with the collection + Lens metadata attached."""
    from campaigns.views import campaign_directory_rows

    now = timezone.now()
    cf = CollectionFilmFactory()
    collection = cf.collection
    # Two active campaigns (different deadlines) + one terminal (must be excluded).
    far = Campaign.objects.create(
        collection=collection,
        proposer=UserFactory(),
        type=CampaignType.ADD,
        status=Campaign.Status.VOTING,
        new_film_tmdb_id=111,
        new_film_title="Far",
        votes_required=10,
        voting_deadline=now + timedelta(days=40),
    )
    near = Campaign.objects.create(
        collection=collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.VOTING,
        remove_film=cf.film,
        votes_required=10,
        voting_deadline=now + timedelta(days=5),
    )
    Campaign.objects.create(
        collection=collection,
        proposer=UserFactory(),
        type=CampaignType.ADD,
        status=Campaign.Status.ENACTED,  # terminal → excluded
        new_film_tmdb_id=222,
        new_film_title="Gone",
    )

    rows = campaign_directory_rows()
    assert [r["id"] for r in rows] == [near.id, far.id]  # soonest deadline first
    assert rows[0]["collection_name"] == collection.name
    assert rows[0]["lens_name"] == collection.lens.name
    assert rows[0]["film_out"] == cf.film.title
    assert rows[1]["film_in"] == "Far"


def test_enact_requires_passed(db):
    cf = CollectionFilmFactory()
    campaign = Campaign.objects.create(
        collection=cf.collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.VOTING,
        remove_film=cf.film,
    )
    with pytest.raises(EnactmentError):
        enact(campaign)


def test_enact_remove_drops_membership_and_records_event(collection_with_two_films):
    collection, film_a, film_b = collection_with_two_films
    # film_a is also in another collection, so removing it here won't orphan it.
    CollectionFilmFactory(film=film_a)
    campaign = Campaign.objects.create(
        collection=collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.PASSED,
        remove_film=film_a,
    )
    enact(campaign)

    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.ENACTED
    assert not CollectionFilm.objects.filter(
        collection=collection, film=film_a
    ).exists()
    assert CollectionFilm.objects.filter(collection=collection, film=film_b).exists()
    assert ScoreEvent.objects.filter(
        kind=ScoreEvent.Kind.MEMBERSHIP_REMOVED, collection=collection
    ).exists()


def test_enact_add_resolves_film_and_adds_membership(db):
    cf = CollectionFilmFactory()
    collection = cf.collection
    resolved = FilmFactory(tmdb_id=550)
    campaign = Campaign.objects.create(
        collection=collection,
        proposer=UserFactory(),
        type=CampaignType.ADD,
        status=Campaign.Status.PASSED,
        new_film_tmdb_id=550,
        new_film_title="Fight Club",
        new_film_year=1999,
    )
    # sync_film is the TMDB boundary — mock it so no network is touched.
    with mock.patch("catalog.tmdb.sync_film", return_value=(resolved, False)) as m:
        enact(campaign)

    m.assert_called_once_with(550)
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.ENACTED
    assert campaign.new_film_id == resolved.id
    assert CollectionFilm.objects.filter(collection=collection, film=resolved).exists()


def test_campaigns_console_requires_staff(member_client, staff_client, db):
    cf = CollectionFilmFactory()
    campaign = Campaign.objects.create(
        collection=cf.collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.VOTING,
        remove_film=cf.film,
    )
    # A member is bounced off the console; staff sees the pages.
    assert member_client.get("/admin/campaigns/").status_code == 302
    assert staff_client.get("/admin/campaigns/").status_code == 200
    assert staff_client.get(f"/admin/campaigns/{campaign.pk}/").status_code == 200
    assert staff_client.get("/admin/campaign-reasons/").status_code == 200


def test_reason_reorder_rewrites_positions(staff_client, member_client, db):
    a = CampaignReason.objects.create(
        code="rz_a", campaign_type="add", label="Za", position=0
    )
    b = CampaignReason.objects.create(
        code="rz_b", campaign_type="add", label="Zb", position=1
    )
    c = CampaignReason.objects.create(
        code="rz_c", campaign_type="add", label="Zc", position=2
    )
    other = CampaignReason.objects.create(
        code="rz_r", campaign_type="remove", label="Zr", position=0
    )

    url = "/admin/campaign-reasons/reorder/"
    # Members can't reorder.
    assert (
        member_client.post(url, {"type": "add", "ids": [c.pk, a.pk, b.pk]}).status_code
        == 302
    )

    # Staff: new order c, a, b → positions 0, 1, 2.
    resp = staff_client.post(
        url,
        {"type": "add", "ids": [c.pk, a.pk, b.pk]},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert resp.json()["ok"]
    a.refresh_from_db()
    b.refresh_from_db()
    c.refresh_from_db()
    assert (c.position, a.position, b.position) == (0, 1, 2)

    # A stray id from another type is ignored, not repositioned.
    staff_client.post(url, {"type": "add", "ids": [other.pk, a.pk]})
    other.refresh_from_db()
    assert other.position == 0


def test_enact_is_idempotent_and_notifies(collection_with_two_films):
    from campaigns.models import CampaignNotification, CampaignVote

    collection, film_a, _film_b = collection_with_two_films
    CollectionFilmFactory(film=film_a)  # keep film_a from orphaning
    proposer = UserFactory()
    campaign = Campaign.objects.create(
        collection=collection,
        proposer=proposer,
        type=CampaignType.REMOVE,
        status=Campaign.Status.PASSED,
        remove_film=film_a,
    )
    voter = UserFactory()
    CampaignVote.objects.create(campaign=campaign, user=voter)

    # a second reference captured while still PASSED — models a concurrent thread
    # / cron that queried the campaign before the first enact committed.
    stale = Campaign.objects.get(pk=campaign.pk)

    enact(campaign)
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.ENACTED
    # approved notification for the proposer AND the voter
    kinds = set(
        CampaignNotification.objects.filter(campaign=campaign).values_list(
            "user_id", "kind"
        )
    )
    assert (proposer.id, "approved") in kinds
    assert (voter.id, "approved") in kinds

    # the concurrent enact is a safe no-op (row-lock re-check) — no duplicate work
    result = enact(stale)
    assert result.status == Campaign.Status.ENACTED
    assert CampaignNotification.objects.filter(campaign=campaign).count() == 2


def test_enact_failure_leaves_campaign_passed(db):
    from unittest import mock

    cf = CollectionFilmFactory()
    campaign = Campaign.objects.create(
        collection=cf.collection,
        proposer=UserFactory(),
        type=CampaignType.ADD,
        status=Campaign.Status.PASSED,
        new_film_tmdb_id=550,
    )
    with (
        mock.patch("catalog.tmdb.sync_film", side_effect=RuntimeError("tmdb down")),
        pytest.raises(RuntimeError),
    ):
        enact(campaign)
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.PASSED  # unchanged, retriable


def test_enact_passed_campaigns_command_reaps(collection_with_two_films):
    from django.core.management import call_command

    collection, film_a, _film_b = collection_with_two_films
    CollectionFilmFactory(film=film_a)
    campaign = Campaign.objects.create(
        collection=collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.PASSED,
        remove_film=film_a,
    )
    from io import StringIO

    call_command("enact_passed_campaigns", stdout=StringIO())
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.ENACTED


@pytest.fixture
def _anthropic_prompt(db):
    """The seeded campaign_validation prompt + an Anthropic LLM to attach."""
    from ai.models import LLM, Prompt

    llm, _ = LLM.objects.get_or_create(
        platform="anthropic", defaults={"model": "claude-x", "api_key": "k"}
    )
    p = Prompt.objects.filter(name="campaign_validation").first()
    if p:
        p.primary_llm = llm
        p.save(update_fields=["primary_llm"])
    else:
        Prompt.objects.create(
            name="campaign_validation",
            description="",
            body="{{PROPOSED_FILM}}",
            primary_llm=llm,
        )
    return llm


def _add_campaign(collection):
    return Campaign.objects.create(
        collection=collection,
        proposer=UserFactory(),
        type=CampaignType.ADD,
        status=Campaign.Status.VALIDATING,
        new_film_tmdb_id=550,
        new_film_title="Fight Club",
        new_film_year=1999,
    )


def test_validation_accept_opens_voting(_anthropic_prompt):
    from unittest import mock

    from campaigns.models import CampaignNotification
    from campaigns.validation import run_validation

    campaign = _add_campaign(CollectionFilmFactory().collection)
    with mock.patch(
        "ai.integrations.call_and_log",
        return_value=("[[DECISION: ACCEPTED]]\nFits the movement.", {}),
    ):
        run_validation(campaign.pk)
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.VOTING
    assert campaign.votes_required == 10
    assert campaign.voting_deadline is not None
    assert CampaignNotification.objects.filter(
        campaign=campaign, kind="validation_accepted", user=campaign.proposer
    ).exists()


def test_validation_reject_sets_rejected(_anthropic_prompt):
    from unittest import mock

    from campaigns.models import CampaignNotification
    from campaigns.validation import run_validation

    campaign = _add_campaign(CollectionFilmFactory().collection)
    with mock.patch(
        "ai.integrations.call_and_log",
        return_value=("[[DECISION: REJECTED]]\nNo connection at all.", {}),
    ):
        run_validation(campaign.pk)
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.VALIDATION_REJECTED
    assert "No connection" in campaign.validation_reason
    assert CampaignNotification.objects.filter(
        campaign=campaign, kind="validation_rejected"
    ).exists()


def test_validation_failure_stays_validating_and_alerts(_anthropic_prompt):
    from unittest import mock

    from campaigns.validation import _notify_validation_failure, run_validation
    from ops.models import InfraNotification

    campaign = _add_campaign(CollectionFilmFactory().collection)
    # A provider error propagates out of run_validation, leaving the campaign
    # VALIDATING (retriable). (The thread wrapper closes the DB connection as
    # correct thread hygiene, so we exercise its two effects directly here.)
    with (
        mock.patch(
            "ai.integrations.call_and_log", side_effect=RuntimeError("api down")
        ),
        pytest.raises(RuntimeError),
    ):
        run_validation(campaign.pk)
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.VALIDATING
    _notify_validation_failure(campaign.pk, RuntimeError("api down"))
    assert InfraNotification.objects.filter(source="campaign_validation").exists()


def _client(user):
    from django.test import Client

    c = Client()
    c.force_login(user)
    return c


def _remove_reason():
    return CampaignReason.objects.filter(campaign_type="remove", is_active=True).first()


def _add_reason():
    return CampaignReason.objects.filter(campaign_type="add", is_active=True).first()


def test_create_remove_opens_voting_via_view(db):
    cf = CollectionFilmFactory()
    r = _client(UserFactory()).post(
        "/campaigns/create/",
        {
            "type": "remove",
            "collection": cf.collection.slug,
            "remove_film": cf.film.id,
            "reasons": [_remove_reason().id],
        },
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert r.json()["ok"]
    camp = Campaign.objects.get(collection=cf.collection)
    assert camp.status == Campaign.Status.VOTING
    assert camp.votes_required == 10


def test_create_second_by_same_user_blocked(db):
    cf = CollectionFilmFactory()
    cf2 = CollectionFilmFactory()
    user = UserFactory()
    client = _client(user)
    payload = {"reasons": [_remove_reason().id], "type": "remove"}
    client.post(
        "/campaigns/create/",
        {**payload, "collection": cf.collection.slug, "remove_film": cf.film.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    r2 = client.post(
        "/campaigns/create/",
        {**payload, "collection": cf2.collection.slug, "remove_film": cf2.film.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert not r2.json()["ok"]
    assert "active campaign" in r2.json()["error"]


def test_create_third_per_collection_blocked(db):
    collection = CollectionFilmFactory().collection
    films = [CollectionFilmFactory(collection=collection).film for _ in range(4)]
    reason = _remove_reason().id
    for f in films[:3]:  # three active campaigns by three users
        _client(UserFactory()).post(
            "/campaigns/create/",
            {
                "type": "remove",
                "collection": collection.slug,
                "remove_film": f.id,
                "reasons": [reason],
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
    r = _client(UserFactory()).post(
        "/campaigns/create/",
        {
            "type": "remove",
            "collection": collection.slug,
            "remove_film": films[3].id,
            "reasons": [reason],
        },
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert not r.json()["ok"]
    assert "maximum number of campaigns" in r.json()["error"]


def test_max_active_per_collection_follows_setting(db):
    from ops.models import Setting

    Setting.objects.update_or_create(
        key="campaign_max_active_per_collection", defaults={"value": "1"}
    )
    collection = CollectionFilmFactory().collection
    films = [CollectionFilmFactory(collection=collection).film for _ in range(2)]
    reason = _remove_reason().id
    payload = lambda f: {  # noqa: E731
        "type": "remove",
        "collection": collection.slug,
        "remove_film": f.id,
        "reasons": [reason],
    }
    first = _client(UserFactory()).post(
        "/campaigns/create/", payload(films[0]), HTTP_X_REQUESTED_WITH="XMLHttpRequest"
    )
    assert first.json()["ok"]
    # The cap is now 1, so a second active campaign is blocked.
    second = _client(UserFactory()).post(
        "/campaigns/create/", payload(films[1]), HTTP_X_REQUESTED_WITH="XMLHttpRequest"
    )
    assert not second.json()["ok"]
    assert "maximum number of campaigns" in second.json()["error"]


def test_max_active_per_user_follows_setting(db):
    from ops.models import Setting

    # Default cap is 1 → a user's second active campaign is blocked...
    Setting.objects.filter(key="campaign_max_active_per_user").delete()
    user = UserFactory()
    cf1, cf2, cf3 = (CollectionFilmFactory() for _ in range(3))
    reason = _remove_reason().id

    def create(cf):
        return _client(user).post(
            "/campaigns/create/",
            {
                "type": "remove",
                "collection": cf.collection.slug,
                "remove_film": cf.film.id,
                "reasons": [reason],
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

    assert create(cf1).json()["ok"]
    blocked = create(cf2)
    assert not blocked.json()["ok"]
    assert "active campaign" in blocked.json()["error"]

    # ...but raising the setting to 2 lets the same user open a second.
    Setting.objects.update_or_create(
        key="campaign_max_active_per_user", defaults={"value": "2"}
    )
    assert create(cf3).json()["ok"]


def test_vote_threshold_flips_to_passed(db):
    cf = CollectionFilmFactory()
    campaign = Campaign.objects.create(
        collection=cf.collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.VOTING,
        remove_film=cf.film,
        votes_required=1,  # cross on the first vote
    )
    r = _client(UserFactory()).post(
        "/campaigns/vote/",
        {"campaign": campaign.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    body = r.json()
    assert body["ok"]
    assert body["ratified"] is True  # deciding vote → page fires the celebration
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.PASSED  # enact runs async on_commit
    assert campaign.votes.count() == 1


def test_add_campaign_blocked_when_film_already_present(db):
    # A member film with a *placeholder* tmdb_id (as legacy/seed data can have),
    # but a real title + year.
    cf = CollectionFilmFactory(
        film__tmdb_id=800111,
        film__title="The 400 Blows",
        film__release_date=date(1959, 6, 3),
    )
    payload = {
        "type": "add",
        "collection": cf.collection.slug,
        "reasons": [_add_reason().id],
        "new_film_tmdb_id": 147,  # the *real* TMDB id — differs from the stored one
        "new_film_title": "The 400 Blows",
        "new_film_year": 1959,
    }
    r = _client(UserFactory()).post(
        "/campaigns/create/", payload, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
    )
    body = r.json()
    assert not body["ok"]
    assert "already in this collection" in body["error"]


def test_search_flags_films_already_in_collection(db):
    """The add/replace film picker flags each TMDB result that's already a member,
    so the modal blocks it right at selection time — matching by tmdb_id AND by
    title+year (the placeholder-id safety net)."""
    # A member stored with a *placeholder* tmdb_id but a real title + year.
    cf = CollectionFilmFactory(
        film__tmdb_id=800222,
        film__title="Breathless",
        film__release_date=date(1960, 3, 16),
    )
    # A second member matched by its real tmdb_id.
    CollectionFilmFactory(collection=cf.collection, film__tmdb_id=269)
    results = [
        {"id": 269, "title": "À bout de souffle", "release_date": "1960-03-16"},
        {"id": 147, "title": "Breathless", "release_date": "1960-03-16"},
        {"id": 999, "title": "Some Other Film", "release_date": "2001-01-01"},
    ]
    with mock.patch("campaigns.views.search_movie", return_value=results):
        r = _client(UserFactory()).get(
            "/campaigns/search/",
            {"q": "breathless", "collection": cf.collection.slug},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
    flag = {m["tmdb_id"]: m["in_collection"] for m in r.json()["results"]}
    assert flag[269] is True  # matched on real tmdb_id
    assert flag[147] is True  # matched on title+year despite the id mismatch
    assert flag[999] is False


def test_search_without_collection_flags_nothing(db):
    """No collection context (e.g. an unrelated search) → nothing is flagged."""
    CollectionFilmFactory(film__tmdb_id=269)
    with mock.patch(
        "campaigns.views.search_movie",
        return_value=[{"id": 269, "title": "X", "release_date": "1960-01-01"}],
    ):
        r = _client(UserFactory()).get(
            "/campaigns/search/",
            {"q": "breathless"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
    assert r.json()["results"][0]["in_collection"] is False


def test_collection_has_film_title_year_branch(db):
    """`_collection_has_film` matches on exact title + release year even when the
    tmdb_id differs (or is absent) — the fallback that catches placeholder ids."""
    from campaigns.views import _collection_has_film

    cf = CollectionFilmFactory(
        film__tmdb_id=800333,
        film__title="Pierrot le Fou",
        film__release_date=date(1965, 11, 5),
    )
    coll = cf.collection
    # id mismatch but title+year match → present.
    assert _collection_has_film(coll, tmdb_id=555, title="pierrot le fou", year=1965)
    # right title, wrong year → not present.
    assert not _collection_has_film(
        coll, tmdb_id=None, title="Pierrot le Fou", year=1999
    )
    # a non-numeric year is tolerated (no crash) → not present via the fallback.
    assert not _collection_has_film(
        coll, tmdb_id=None, title="Pierrot le Fou", year="n/a"
    )


def test_open_voting_snapshots_window_and_votes_settings(db):
    """Opening voting reads `campaign_voting_window_days` for the deadline and
    snapshots `campaign_votes_required` onto the campaign, so a later settings
    change can't move the goalposts on an in-flight campaign."""
    from ops.models import Setting

    Setting.objects.update_or_create(
        key="campaign_voting_window_days", defaults={"value": "30"}
    )
    Setting.objects.update_or_create(
        key="campaign_votes_required", defaults={"value": "7"}
    )
    cf = CollectionFilmFactory()
    before = timezone.now()
    r = _client(UserFactory()).post(
        "/campaigns/create/",
        {
            "type": "remove",
            "collection": cf.collection.slug,
            "remove_film": cf.film.id,
            "reasons": [_remove_reason().id],
        },
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert r.json()["ok"]
    camp = Campaign.objects.get(collection=cf.collection)
    assert camp.votes_required == 7  # snapshotted from the setting
    delta = camp.voting_deadline - before
    assert timedelta(days=30, minutes=-1) <= delta <= timedelta(days=30, minutes=1)

    # Raising the threshold later leaves the in-flight campaign's snapshot alone.
    Setting.objects.update_or_create(
        key="campaign_votes_required", defaults={"value": "99"}
    )
    camp.refresh_from_db()
    assert camp.votes_required == 7


def test_directory_includes_passed_posters_and_excludes_validating(db):
    """The directory includes PASSED (as `implementing`), carries per-type poster /
    proposer / vote fields, and excludes not-yet-public VALIDATING campaigns."""
    from campaigns.views import campaign_directory_rows

    cf = CollectionFilmFactory(film__poster_path="/out.jpg")
    coll = cf.collection
    now = timezone.now()
    # A PASSED remove (implementing) with a member-film poster + one vote.
    passed = Campaign.objects.create(
        collection=coll,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.PASSED,
        remove_film=cf.film,
        votes_required=10,
        voting_deadline=now + timedelta(days=5),
    )
    CampaignVote.objects.create(campaign=passed, user=UserFactory())
    # A VOTING add with a snapshot poster path.
    Campaign.objects.create(
        collection=coll,
        proposer=UserFactory(),
        type=CampaignType.ADD,
        status=Campaign.Status.VOTING,
        new_film_tmdb_id=42,
        new_film_title="X",
        new_film_poster_path="/in.jpg",
        votes_required=10,
        voting_deadline=now + timedelta(days=6),
    )
    # A VALIDATING add — must NOT appear (not yet public).
    Campaign.objects.create(
        collection=coll,
        proposer=UserFactory(),
        type=CampaignType.ADD,
        status=Campaign.Status.VALIDATING,
        new_film_tmdb_id=43,
        new_film_title="Hidden",
    )

    rows = {r["type"]: r for r in campaign_directory_rows()}
    assert set(rows) == {"remove", "add"}  # VALIDATING excluded
    assert rows["remove"]["implementing"] is True
    assert rows["remove"]["nvotes"] == 1
    assert rows["remove"]["poster_out"].endswith("/out.jpg")
    assert rows["remove"]["poster_in"] == ""
    assert rows["add"]["implementing"] is False
    assert rows["add"]["poster_in"].endswith("/in.jpg")
    assert rows["add"]["poster_out"] == ""
    assert rows["add"]["proposer"]


def test_community_context_includes_campaign_directory(db):
    """The /community view surfaces the directory rows in its context."""
    cf = CollectionFilmFactory()
    Campaign.objects.create(
        collection=cf.collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.VOTING,
        remove_film=cf.film,
        votes_required=10,
        voting_deadline=timezone.now() + timedelta(days=5),
    )
    r = _client(UserFactory()).get("/community/")
    assert r.status_code == 200
    ids = [row["id"] for row in r.context["campaign_dir"]]
    assert Campaign.objects.get(collection=cf.collection).id in ids


def test_collection_films_endpoint_renders_region(db):
    cf = CollectionFilmFactory()
    r = _client(UserFactory()).get(
        f"/c/{cf.collection.slug}/films/",
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert r.status_code == 200
    html = r.json()["html"]
    assert "coll__films" in html
    assert cf.film.title in html  # the member film is in the re-rendered region


def test_passed_campaign_shows_as_implementing_on_panel(db):
    from campaigns.views import campaign_panel_context

    cf = CollectionFilmFactory()
    other = CollectionFilmFactory(
        collection=cf.collection
    )  # second film so panel non-trivial
    passed = Campaign.objects.create(
        collection=cf.collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.PASSED,
        remove_film=cf.film,
        votes_required=1,
    )
    voting = Campaign.objects.create(
        collection=cf.collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.VOTING,
        remove_film=other.film,
        votes_required=1,
    )
    ctx = campaign_panel_context(cf.collection, UserFactory())
    by_id = {r["c"].id: r for r in ctx["campaign_rows"]}
    # Both a PASSED (implementing) and a VOTING campaign are on the panel.
    assert by_id[passed.id]["implementing"] is True
    assert by_id[voting.id]["implementing"] is False
    # Status is in the signature so the client refreshes on a state change.
    assert f"{passed.id}:passed:" in ctx["campaign_sig"]


def test_unvote_removes_vote(db):
    cf = CollectionFilmFactory()
    campaign = Campaign.objects.create(
        collection=cf.collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.VOTING,
        remove_film=cf.film,
        votes_required=10,
    )
    voter = UserFactory()
    client = _client(voter)
    client.post(
        "/campaigns/vote/",
        {"campaign": campaign.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert campaign.votes.filter(user=voter).exists()
    client.post(
        "/campaigns/unvote/",
        {"campaign": campaign.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert not campaign.votes.filter(user=voter).exists()


def test_notifications_poll_and_ack(db):
    from campaigns.models import CampaignNotification

    cf = CollectionFilmFactory()
    user = UserFactory()
    campaign = Campaign.objects.create(
        collection=cf.collection,
        proposer=user,
        type=CampaignType.REMOVE,
        status=Campaign.Status.EXPIRED,
        remove_film=cf.film,
    )
    n = CampaignNotification.objects.create(
        user=user, campaign=campaign, kind=CampaignNotification.Kind.EXPIRED
    )
    client = _client(user)
    data = client.get("/campaigns/notifications/").json()["notifications"]
    assert len(data) == 1 and data[0]["id"] == n.id
    client.post(f"/campaigns/notifications/{n.id}/ack/")
    n.refresh_from_db()
    assert n.acknowledged_at is not None
    # acked → no longer polled
    assert client.get("/campaigns/notifications/").json()["notifications"] == []


def test_unvote_before_enact_excludes_from_approval(collection_with_two_films):
    from campaigns.models import CampaignNotification, CampaignVote

    collection, film_a, _b = collection_with_two_films
    CollectionFilmFactory(film=film_a)
    campaign = Campaign.objects.create(
        collection=collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.PASSED,
        remove_film=film_a,
    )
    stayed = UserFactory()
    left = UserFactory()
    CampaignVote.objects.create(campaign=campaign, user=stayed)
    # `left` voted then removed their vote before enactment
    CampaignVote.objects.create(campaign=campaign, user=left).delete()
    enact(campaign)
    notified = set(
        CampaignNotification.objects.filter(
            campaign=campaign, kind="approved"
        ).values_list("user_id", flat=True)
    )
    assert stayed.id in notified
    assert left.id not in notified  # unvoted → no approval toast


def test_expire_campaigns_command(db):
    from io import StringIO

    from django.core.management import call_command

    from campaigns.models import CampaignNotification

    cf = CollectionFilmFactory()
    proposer = UserFactory()
    overdue = Campaign.objects.create(
        collection=cf.collection,
        proposer=proposer,
        type=CampaignType.REMOVE,
        status=Campaign.Status.VOTING,
        remove_film=cf.film,
        votes_required=10,
        voting_deadline=timezone.now() - timedelta(days=1),
    )
    # a not-yet-overdue one is left alone
    cf2 = CollectionFilmFactory()
    live = Campaign.objects.create(
        collection=cf2.collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.VOTING,
        remove_film=cf2.film,
        votes_required=10,
        voting_deadline=timezone.now() + timedelta(days=30),
    )
    call_command("expire_campaigns", stdout=StringIO())
    overdue.refresh_from_db()
    live.refresh_from_db()
    assert overdue.status == Campaign.Status.EXPIRED
    assert live.status == Campaign.Status.VOTING
    assert CampaignNotification.objects.filter(
        campaign=overdue, user=proposer, kind="expired"
    ).exists()


def test_duplicate_vote_blocked(db):
    cf = CollectionFilmFactory()
    campaign = Campaign.objects.create(
        collection=cf.collection,
        proposer=UserFactory(),
        type=CampaignType.REMOVE,
        status=Campaign.Status.VOTING,
        remove_film=cf.film,
    )
    user = UserFactory()
    CampaignVote.objects.create(campaign=campaign, user=user)
    with pytest.raises(IntegrityError), transaction.atomic():
        CampaignVote.objects.create(campaign=campaign, user=user)


# ---- features only: a campaign cannot bring a short into the canon -----------


def test_a_campaign_to_add_a_short_is_refused_when_it_is_made(db):
    cf = CollectionFilmFactory()
    payload = {
        "type": "add",
        "collection": cf.collection.slug,
        "reasons": [_add_reason().id],
        "new_film_tmdb_id": 662,
        "new_film_title": "La Jetée",
        "new_film_year": 1962,
    }
    with (
        mock.patch("catalog.tmdb.movie_runtime", return_value=29),
        mock.patch("catalog.tmdb.movie_directors", return_value="Chris Marker"),
    ):
        r = _client(UserFactory()).post(
            "/campaigns/create/", payload, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
        )
    body = r.json()
    assert not body["ok"]
    assert "feature films only" in body["error"]
    assert not Campaign.objects.filter(new_film_tmdb_id=662).exists()


def test_enacting_a_campaign_whose_film_is_a_short_adds_nothing(db):
    cf = CollectionFilmFactory()
    short = FilmFactory(tmdb_id=662, runtime=29)
    campaign = Campaign.objects.create(
        collection=cf.collection,
        proposer=UserFactory(),
        type=CampaignType.ADD,
        status=Campaign.Status.PASSED,
        new_film_tmdb_id=662,
        new_film_title="La Jetée",
        new_film_year=1962,
    )
    with (
        mock.patch("catalog.tmdb.sync_film", return_value=(short, False)),
        pytest.raises(EnactmentError, match="feature films only"),
    ):
        enact(campaign)
    campaign.refresh_from_db()
    assert campaign.status == Campaign.Status.PASSED
    assert not CollectionFilm.objects.filter(film=short).exists()
