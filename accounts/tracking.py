"""The accounts app's groups of the tracking feed: "Your Letterboxd" (emitted
by ``accounts.letterboxd_sync``) and "Your Goals" (emitted here, from the goal
toggle). Registered at accounts' app-ready."""

from django.utils.html import format_html

from tracking.models import TrackerEvent
from tracking.registry import register_group


def _goal_key(collection_id):
    return f"goal:{collection_id}"


def on_goal_set(user, collection):
    TrackerEvent.emit(
        user,
        TrackerEvent.Source.GOAL_SET,
        format_html("You set {} as a goal.", format_html("<b>{}</b>", collection.name)),
        f"/c/{collection.slug}/",
        subject=("collection", collection.pk),
        key=_goal_key(collection.pk),
    )


def on_goal_removed(user, collection):
    TrackerEvent.drop(user, _goal_key(collection.pk))


register_group(
    "Your Letterboxd",
    icon="check",
    sources=(TrackerEvent.Source.LETTERBOXD_SYNCED,),
    empty="Nothing synced from Letterboxd yet.",
    empty_url="/settings/#data-import",
    empty_label="Connect your Letterboxd",
)

register_group(
    "Your Goals",
    icon="flag",
    sources=(TrackerEvent.Source.GOAL_SET, TrackerEvent.Source.GOAL_EMAIL),
    empty="No goals yet.",
    empty_url="/profile/#canon",
    empty_label="Set a goal",
)
