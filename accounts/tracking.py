"""The "Your Letterboxd" group of the tracking feed. The events themselves are
emitted by ``accounts.letterboxd_sync``; registered at accounts' app-ready."""

from tracking.models import TrackerEvent
from tracking.registry import register_group

register_group(
    "Your Letterboxd",
    icon="check",
    sources=(TrackerEvent.Source.LETTERBOXD_SYNCED,),
    empty="Nothing synced from Letterboxd yet.",
    empty_url="/settings/#data-import",
    empty_label="Connect your Letterboxd",
)
