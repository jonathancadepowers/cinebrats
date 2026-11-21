"""Tests for the generic tracking feed — the emit/drop API, the group registry,
and that the campaign/editorial hooks record events into the right groups."""

from django.test import override_settings

from tests.factories import CollectionFilmFactory, LensFactory, UserFactory
from tracking.models import TrackerEvent
from tracking.registry import groups, groups_for

SRC = TrackerEvent.Source


def _client(user):
    from django.test import Client

    c = Client()
    c.force_login(user)
    return c


def test_emit_creates_event(db):
    u = UserFactory()
    e = TrackerEvent.emit(u, SRC.CAMPAIGN_CREATED, "hi", "/x/", subject=("campaign", 7))
    assert (
        e.pk
        and e.user_id == u.id
        and e.subject_type == "campaign"
        and e.subject_id == 7
    )
    assert (
        TrackerEvent.emit(u.id, SRC.EDITORIAL_VOTE, "yo").user_id == u.id
    )  # accepts pk


def test_emit_is_best_effort_and_swallows_errors(db):
    """A feed write that blows up internally returns None and never propagates —
    the triggering action must not break because the feed hiccupped."""
    from unittest import mock

    u = UserFactory()
    with mock.patch.object(
        TrackerEvent.objects, "create", side_effect=RuntimeError("db down")
    ):
        assert TrackerEvent.emit(u, SRC.CAMPAIGN_CREATED, "boom") is None  # no raise
    assert not TrackerEvent.objects.filter(user=u).exists()


def test_emit_is_idempotent_on_key(db):
    u = UserFactory()
    a = TrackerEvent.emit(u, SRC.CAMPAIGN_VOTED, "v1", key="k1")
    b = TrackerEvent.emit(u, SRC.CAMPAIGN_VOTED, "v2 (ignored)", key="k1")
    assert a.pk == b.pk
    assert TrackerEvent.objects.filter(user=u, key="k1").count() == 1
    TrackerEvent.emit(u, SRC.CAMPAIGN_VOTED, "again")
    TrackerEvent.emit(u, SRC.CAMPAIGN_VOTED, "again")
    assert (
        TrackerEvent.objects.filter(user=u, key="").count() == 2
    )  # keyless = new each


def test_drop_removes_keyed_event(db):
    u = UserFactory()
    TrackerEvent.emit(u, SRC.CAMPAIGN_VOTED, "v", key="k2")
    TrackerEvent.drop(u, "k2")
    assert not TrackerEvent.objects.filter(user=u, key="k2").exists()
    TrackerEvent.drop(u, "k2")  # no-op, doesn't raise


def test_groups_partition_events_by_source(db):
    labels = [g["label"] for g in groups()]
    assert labels == [
        "Your Letterboxd",  # accounts is ready before the community apps
        "Your Goals",
        "Your Campaigns",
        "Campaigns You've Voted On",
        "Your Editorial Votes",
        "Your Tracks",
    ]

    u = UserFactory()
    TrackerEvent.emit(u, SRC.CAMPAIGN_CREATED, "started")
    TrackerEvent.emit(u, SRC.CAMPAIGN_VOTED, "voted")
    TrackerEvent.emit(u, SRC.CAMPAIGN_VOTE_RESULT, "voted-campaign passed")
    TrackerEvent.emit(u, SRC.EDITORIAL_VOTE, "editorial")

    by_label = {g["label"]: g for g in groups_for(u)}
    assert [e.message for e in by_label["Your Campaigns"]["events"]] == ["started"]
    assert {e.source for e in by_label["Campaigns You've Voted On"]["events"]} == {
        "campaign_voted",
        "campaign_vote_result",
    }
    assert [e.message for e in by_label["Your Editorial Votes"]["events"]] == [
        "editorial"
    ]


def test_campaign_create_and_vote_emit_events(db):
    from campaigns.models import Campaign, CampaignReason

    cf = CollectionFilmFactory()
    reason = CampaignReason.objects.filter(
        campaign_type="remove", is_active=True
    ).first()
    proposer = UserFactory()
    _client(proposer).post(
        "/campaigns/create/",
        {
            "type": "remove",
            "collection": cf.collection.slug,
            "remove_film": cf.film.id,
            "reasons": [reason.id],
        },
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert TrackerEvent.objects.filter(
        user=proposer, source=SRC.CAMPAIGN_CREATED
    ).exists()

    campaign = Campaign.objects.get(proposer=proposer)
    voter = UserFactory()
    _client(voter).post(
        "/campaigns/vote/",
        {"campaign": campaign.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert (
        TrackerEvent.objects.filter(user=voter, source=SRC.CAMPAIGN_VOTED).count() == 1
    )
    _client(voter).post(
        "/campaigns/unvote/",
        {"campaign": campaign.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert not TrackerEvent.objects.filter(
        user=voter, source=SRC.CAMPAIGN_VOTED
    ).exists()


def test_enacted_gives_voter_the_vote_result_source(db):
    # A passed campaign's voter copy lands in the "voted on" group, not "your".
    from campaigns.models import Campaign, CampaignType, CampaignVote
    from campaigns.services import enact

    cf = CollectionFilmFactory()
    CollectionFilmFactory(collection=cf.collection)  # keep the collection non-empty
    proposer, voter = UserFactory(), UserFactory()
    campaign = Campaign.objects.create(
        collection=cf.collection,
        proposer=proposer,
        type=CampaignType.REMOVE,
        status=Campaign.Status.PASSED,
        remove_film=cf.film,
    )
    CampaignVote.objects.create(campaign=campaign, user=voter)
    enact(campaign)
    assert TrackerEvent.objects.filter(
        user=voter, source=SRC.CAMPAIGN_VOTE_RESULT
    ).exists()
    assert not TrackerEvent.objects.filter(
        user=voter, source=SRC.CAMPAIGN_RESULT
    ).exists()


def test_group_pagination(db):
    from tracking.registry import PER_PAGE, group_page, groups_for

    u = UserFactory()
    for i in range(PER_PAGE + 3):
        TrackerEvent.emit(u, SRC.CAMPAIGN_CREATED, f"e{i}")

    yc = next(g for g in groups_for(u) if g["key"] == "your-campaigns")
    assert len(yc["events"]) == PER_PAGE  # first page only
    assert yc["count"] == PER_PAGE + 3  # header badge shows the true total
    assert yc["num_pages"] == 2 and list(yc["page_range"]) == [1, 2]

    rows, more = group_page(u, "your-campaigns", 2)
    assert len(rows) == 3 and more is False
    assert group_page(u, "no-such-group", 1) == ([], False)

    # the "Load more" endpoint returns the next page's rendered rows
    r = _client(u).get(
        "/settings/tracking/your-campaigns/?page=2",
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    j = r.json()
    assert j["has_more"] is False
    assert j["html"].count('class="trk-event"') == 3


def test_created_event_bolds_film_and_collection_titles(db):
    # A real campaign-created event stores safe HTML with the titles bolded.
    from campaigns.models import CampaignReason

    cf = CollectionFilmFactory()
    reason = CampaignReason.objects.filter(
        campaign_type="remove", is_active=True
    ).first()
    proposer = UserFactory()
    _client(proposer).post(
        "/campaigns/create/",
        {
            "type": "remove",
            "collection": cf.collection.slug,
            "remove_film": cf.film.id,
            "reasons": [reason.id],
        },
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    ev = TrackerEvent.objects.get(user=proposer, source=SRC.CAMPAIGN_CREATED)
    assert f"<b>{cf.film.title}</b>" in ev.message
    assert f"<b>{cf.collection.name}</b>" in ev.message


def test_validation_and_expired_results_emit_with_bold_titles(db):
    from campaigns import tracking as ctrack
    from campaigns.models import Campaign, CampaignType

    cf = CollectionFilmFactory()
    proposer = UserFactory()
    campaign = Campaign.objects.create(
        collection=cf.collection,
        proposer=proposer,
        type=CampaignType.REMOVE,
        status=Campaign.Status.VOTING,
        remove_film=cf.film,
    )
    film_b = f"<b>{cf.film.title}</b>"
    coll_b = f"<b>{cf.collection.name}</b>"

    ctrack.on_validation_result(campaign, accepted=True)
    accepted = TrackerEvent.objects.get(
        user=proposer, key=f"campaign_result:accepted:{campaign.id}"
    )
    assert film_b in accepted.message and coll_b in accepted.message
    assert "open for voting" in accepted.message

    ctrack.on_validation_result(campaign, accepted=False)
    assert TrackerEvent.objects.filter(
        user=proposer, key=f"campaign_result:rejected:{campaign.id}"
    ).exists()

    ctrack.on_expired(campaign)
    expired = TrackerEvent.objects.get(
        user=proposer, key=f"campaign_result:expired:{campaign.id}"
    )
    assert "expired" in expired.message and film_b in expired.message


def test_editorial_vote_emits_bold_and_month_then_revoke_drops(db):
    import datetime

    from editorial.models import Nomination, Poll, Vote

    lens = LensFactory()
    nom = Nomination.objects.create(
        type=lens, name="German Expressionism", short_description="One. Two."
    )
    poll = Poll.objects.create(month=datetime.date(2026, 7, 1), status="open")
    poll.nominations.add(nom)
    u = UserFactory()
    _client(u).post(
        "/community/vote/",
        {"nomination": nom.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    ev = TrackerEvent.objects.get(user=u, source=SRC.EDITORIAL_VOTE)
    month = Vote.objects.get(user=u, nomination=nom).month_start.strftime("%B %Y")
    assert "<b>German Expressionism</b>" in ev.message  # nomination title bolded
    assert f"in {month}'s {lens.name} voting" in ev.message  # specific month & year
    assert "this month" not in ev.message

    # revoking that vote drops the event
    _client(u).post(
        "/community/vote/revoke/",
        {"nomination": nom.id},
        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
    )
    assert not TrackerEvent.objects.filter(user=u, source=SRC.EDITORIAL_VOTE).exists()


@override_settings(SHOW_COMMUNITY_FEATURES=True, SHOW_TRACKING_FEED=True)
def test_settings_renders_tracking_sub_boxes(db):
    """With the card shown and the community features exposed, every registered
    group has a box."""
    u = UserFactory()
    TrackerEvent.emit(u, SRC.CAMPAIGN_CREATED, "you started a campaign", "/c/x/")
    page = _client(u).get("/settings/")
    assert page.status_code == 200
    body = page.content.decode()
    assert "Things You" in body
    assert body.count("trk-sub__h") >= 3  # the three collapsible sub-boxes
    assert "you started a campaign" in body  # the event, inside its group


@override_settings(SHOW_TRACKING_FEED=True)
def test_community_tracking_groups_are_hidden_while_the_feature_is(db):
    """Campaigns and the editorial poll are not exposed yet, so their groups show
    no box — but their events are still recorded (nothing backend changed)."""
    u = UserFactory()
    TrackerEvent.emit(u, SRC.CAMPAIGN_CREATED, "you started a campaign", "/c/x/")
    body = _client(u).get("/settings/").content.decode()
    assert "Your Campaigns" not in body
    assert "Your Editorial Votes" not in body
    assert "you started a campaign" not in body
    assert "Your Tracks" in body  # the groups that are exposed still render
    assert TrackerEvent.objects.filter(user=u, source=SRC.CAMPAIGN_CREATED).exists()
