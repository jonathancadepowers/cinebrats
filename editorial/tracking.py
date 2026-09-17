"""Editorial-vote → tracking-feed hooks + the "Your Editorial Votes" section.
``editorial`` depends on ``tracking``; registered at editorial's app-ready."""

from django.utils.html import format_html

from tracking.models import TrackerEvent
from tracking.registry import register_group

SRC = TrackerEvent.Source
_URL = "/community#editorial"


def _key(user_id, type_id, month_start):
    return f"editorial_vote:{type_id}:{month_start:%Y-%m}:{user_id}"


def on_vote(vote):
    TrackerEvent.emit(
        vote.user_id,
        SRC.EDITORIAL_VOTE,
        format_html(
            "You voted for {} in {}'s {} voting.",
            format_html("<b>{}</b>", vote.nomination.name),  # a proposed Collection
            vote.month_start.strftime("%B %Y"),  # e.g. "July 2026"
            vote.type.name,
        ),
        _URL,
        subject=("nomination", vote.nomination_id),
        key=_key(vote.user_id, vote.type_id, vote.month_start),
    )


def on_revoke(user_id, type_id, month_start):
    TrackerEvent.drop(user_id, _key(user_id, type_id, month_start))


register_group(
    "Your Editorial Votes",
    icon="check",
    sources=(SRC.EDITORIAL_VOTE,),
    empty=(
        "No editorial votes yet. Each month you get one vote per Lens on which "
        "collection gets built next."
    ),
    empty_url="/community/",
    empty_label="Vote in this month's poll",
    feature="community",
)
