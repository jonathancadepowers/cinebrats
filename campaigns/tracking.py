"""Campaign → tracking-feed hooks + the tracking-section groups.

Emits ``TrackerEvent``s at the campaign lifecycle choke points (called from the
same places that fire ``CampaignNotification``) and registers the two campaign
**activity groups** shown on /settings. ``campaigns`` depends on ``tracking``,
never the reverse. Registered at campaigns' app-ready.
"""

from django.utils.html import format_html

from tracking.models import TrackerEvent
from tracking.registry import register_group

SRC = TrackerEvent.Source


def _b(text):
    """A bolded, HTML-escaped title (film or collection) for a feed message."""
    return format_html("<b>{}</b>", text)


def _url(campaign):
    return f"/c/{campaign.collection.slug}/"


def _coll(campaign):
    return _b(campaign.collection.name)


def _phrase(campaign):
    """Lowercase action phrase with the film title(s) bolded, e.g. 'add **Breathless**'."""
    if campaign.type == "remove":
        return format_html("remove {}", _b(campaign.remove_film.title))
    if campaign.type == "replace":
        return format_html(
            "replace {} with {}",
            _b(campaign.remove_film.title),
            _b(campaign.new_film_title),
        )
    return format_html("add {}", _b(campaign.new_film_title))


# ── lifecycle emits ─────────────────────────────────────────────────────────


def on_created(campaign):
    TrackerEvent.emit(
        campaign.proposer_id,
        SRC.CAMPAIGN_CREATED,
        format_html(
            "You started a campaign to {} in {}.", _phrase(campaign), _coll(campaign)
        ),
        _url(campaign),
        subject=("campaign", campaign.id),
        key=f"campaign_created:{campaign.id}",
    )


def on_voted(campaign, user_id):
    TrackerEvent.emit(
        user_id,
        SRC.CAMPAIGN_VOTED,
        format_html(
            "You voted for the campaign to {} in {}.",
            _phrase(campaign),
            _coll(campaign),
        ),
        _url(campaign),
        subject=("campaign", campaign.id),
        key=f"campaign_voted:{campaign.id}:{user_id}",
    )


def on_unvoted(campaign, user_id):
    TrackerEvent.drop(user_id, f"campaign_voted:{campaign.id}:{user_id}")


def on_validation_result(campaign, *, accepted):
    if accepted:
        msg = format_html(
            "Your campaign to {} in {} was approved — it's open for voting.",
            _phrase(campaign),
            _coll(campaign),
        )
        key = f"campaign_result:accepted:{campaign.id}"
    else:
        msg = format_html(
            "Your campaign to {} in {} was rejected in editorial review.",
            _phrase(campaign),
            _coll(campaign),
        )
        key = f"campaign_result:rejected:{campaign.id}"
    TrackerEvent.emit(
        campaign.proposer_id,
        SRC.CAMPAIGN_RESULT,
        msg,
        _url(campaign),
        subject=("campaign", campaign.id),
        key=key,
    )


def on_enacted(campaign):
    TrackerEvent.emit(
        campaign.proposer_id,
        SRC.CAMPAIGN_RESULT,
        format_html(
            "Your campaign to {} in {} passed and was applied to the Collection.",
            _phrase(campaign),
            _coll(campaign),
        ),
        _url(campaign),
        subject=("campaign", campaign.id),
        key=f"campaign_result:enacted:{campaign.id}:{campaign.proposer_id}",
    )
    for uid in campaign.votes.values_list("user_id", flat=True):
        if uid == campaign.proposer_id:
            continue
        TrackerEvent.emit(
            uid,
            SRC.CAMPAIGN_VOTE_RESULT,  # a voter's copy → the "voted on" group
            format_html(
                "A campaign you voted for — {} in {} — passed and was applied.",
                _phrase(campaign),
                _coll(campaign),
            ),
            _url(campaign),
            subject=("campaign", campaign.id),
            key=f"campaign_vote_result:enacted:{campaign.id}:{uid}",
        )


def on_expired(campaign):
    TrackerEvent.emit(
        campaign.proposer_id,
        SRC.CAMPAIGN_RESULT,
        format_html(
            "Your campaign to {} in {} expired without reaching enough votes.",
            _phrase(campaign),
            _coll(campaign),
        ),
        _url(campaign),
        subject=("campaign", campaign.id),
        key=f"campaign_result:expired:{campaign.id}",
    )


# ── tracking-section groups (a collapsible sub-box of activity per type) ─────

register_group(
    "Your Campaigns",
    icon="flag",
    sources=(SRC.CAMPAIGN_CREATED, SRC.CAMPAIGN_RESULT),
    empty=(
        "You have not started a campaign yet. Propose adding, removing or "
        "swapping a film in any collection and its progress shows up here."
    ),
    empty_url="/canon/",
    empty_label="Find a collection",
    feature="community",
)
register_group(
    "Campaigns You've Voted On",
    icon="vote",
    sources=(SRC.CAMPAIGN_VOTED, SRC.CAMPAIGN_VOTE_RESULT),
    empty=(
        "No votes cast yet. Back another member's proposed change to the canon "
        "and you will be told how it turns out."
    ),
    empty_url="/community/",
    empty_label="See active campaigns",
    feature="community",
)
