"""Track → tracking-feed hooks + the "Your Tracks" section.
``tracks`` depends on ``tracking``; registered at tracks' app-ready."""

from django.utils.html import format_html

from tracking.models import TrackerEvent
from tracking.registry import register_group

SRC = TrackerEvent.Source


def _key(track_id):
    return f"track_created:{track_id}"


def on_track_created(track):
    TrackerEvent.emit(
        track.user_id,
        SRC.TRACK_CREATED,
        format_html("You started the track {}.", format_html("<b>{}</b>", track.title)),
        f"/t/{track.slug}/",
        subject=("track", track.pk),
        key=_key(track.pk),
    )


def on_track_deleted(track):
    """The track is gone, so its feed entry should go with it."""
    TrackerEvent.drop(track.user_id, _key(track.pk))


register_group(
    "Your Tracks",
    icon="list",
    sources=(SRC.TRACK_CREATED,),
    empty=(
        "No tracks yet. A track is your own list of films — any film, canon or "
        "not — grouped under a title."
    ),
    empty_url="/profile/",
    empty_label="Start a track",
)
