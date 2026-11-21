"""Letterboxd sync: a member's public diary feed, read once a day.

A member connects their Letterboxd username once (``connect``); from then on
the hourly ``sync_letterboxd`` job reads ``https://letterboxd.com/<name>/rss/``
for each member at most once a day (``sync_connection``) and logs every new
diary entry here through ``scoring.mutations.log_film``, so a synced film
scores, writes the ledger and pings webhooks exactly as a hand-logged one.

The feed is the ONE Letterboxd surface this touches. One GET per member per
run, a User-Agent naming the site, a 15-second timeout, and a member whose feed
404s ``LetterboxdConnection.BROKEN_AFTER`` runs in a row is never polled again
until they reconnect. Nothing is ever written to Letterboxd.

Rules per entry, oldest first, only entries published after the connection's
cursor (``last_entry_at``):

* The film is matched by the entry's TMDB id (a film we hold costs no call),
  else by title and year as the export import does; no match is counted and
  skipped.
* A film not logged here is logged with the entry's watched date and its
  rating mapped through the member's rating map.
* A film already logged here only takes the entry's rating, and only when it
  differs: nothing else moves, nothing is ever unlogged, Tracks are untouched.
"""

import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime

from defusedxml import ElementTree as SafeET
from defusedxml.common import DefusedXmlException
from django.db import transaction
from django.utils import timezone
from django.utils.html import format_html

from catalog.models import Film
from catalog.tmdb import TMDBError, sync_film

from .letterboxd import DEFAULT_RATING_MAP, normalize_rating_map, resolve_film
from .models import (
    LETTERBOXD_SYNC_USERNAME_RE,
    LetterboxdConnection,
    LetterboxdImport,
    PendingLetterboxdImport,
    UserFilm,
)

USER_AGENT = "CineBrats/1.0 (+https://cinebrats.com; Letterboxd diary sync)"
TIMEOUT = 15
# The connect request syncs inline, so it stops here and leaves the rest of the
# feed to the next hourly run rather than outlive the dyno's 30-second limit.
CONNECT_BUDGET_SECONDS = 18
MAX_FEED_BYTES = 2 * 1024 * 1024

_NS = {"lb": "https://letterboxd.com", "tmdb": "https://themoviedb.org"}

NOT_FOUND = "We can't find that Letterboxd account."
NOT_A_FEED = "not a feed"
UNREACHABLE = "We couldn't reach Letterboxd just now. Try again in a minute."
BAD_USERNAME = "Enter a Letterboxd username."


class FeedError(Exception):
    """The feed could not be read (network, timeout, a non-404 HTTP error, or
    something that is not a feed)."""


class FeedNotFoundError(FeedError):
    """Letterboxd answered 404: no such member, or no public feed."""


class ConnectError(Exception):
    """A connect attempt failed; ``str(exc)`` is the sentence to show."""


@dataclass(frozen=True)
class Entry:
    published: datetime
    title: str
    year: int | None
    tmdb_id: int | None
    rating: float | None
    watched: date | None


@dataclass
class SyncResult:
    logged: list = field(
        default_factory=list
    )  # Film ids logged here for the first time
    rerated: int = 0
    unchanged: int = 0
    unresolved: int = 0
    complete: bool = True


def normalize_username(raw):
    """The lowercased username from a bare name, an ``@name`` or a profile URL,
    or ``""`` when it is not a Letterboxd username."""
    v = (raw or "").strip()
    marker = "letterboxd.com/"
    i = v.lower().find(marker)
    if i != -1:
        v = v[i + len(marker) :]
    v = v.lstrip("@").strip("/").split("/")[0].lower()
    return v if LETTERBOXD_SYNC_USERNAME_RE.match(v) else ""


def _get(url):
    """The network chokepoint (tests patch this). Returns the body bytes."""
    req = urllib.request.Request(  # noqa: S310  (a fixed https URL built from a validated username)
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml"}
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:  # noqa: S310  # nosec B310
            return resp.read(MAX_FEED_BYTES)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise FeedNotFoundError("HTTP 404") from exc
        raise FeedError(f"HTTP {exc.code}") from exc
    except OSError as exc:  # URLError and timeouts are both OSErrors
        raise FeedError(f"request failed: {exc}") from exc


def _text(item, path):
    node = item.find(path, _NS)
    return (node.text or "").strip() if node is not None and node.text else ""


def _int(raw):
    return int(raw) if raw.isdigit() else None


def _rating(raw):
    try:
        r = float(raw)
    except ValueError:
        return None
    return r if 0 < r <= 5 else None


def _date(raw):
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _published(raw):
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if dt is None or dt.tzinfo is None:
        return None
    return dt.astimezone(UTC)


def parse_feed(body):
    """The film entries in a feed, newest first as Letterboxd lists them.
    Items that are not films (a list, a review of nothing) are left out, as is
    any item with no publication time, since that is the cursor. Parsed with
    ``defusedxml``, which refuses entity tricks rather than expanding them."""
    try:
        root = SafeET.fromstring(body)
    except (SafeET.ParseError, DefusedXmlException) as exc:
        raise FeedError(NOT_A_FEED) from exc
    if root.tag != "rss":
        raise FeedError(NOT_A_FEED)
    out = []
    for item in root.iter("item"):
        title = _text(item, "lb:filmTitle")
        published = _published(_text(item, "pubDate"))
        if not title or published is None:
            continue
        out.append(
            Entry(
                published=published,
                title=title[:300],
                year=_int(_text(item, "lb:filmYear")),
                tmdb_id=_int(_text(item, "tmdb:movieId")),
                rating=_rating(_text(item, "lb:memberRating")),
                watched=_date(_text(item, "lb:watchedDate")),
            )
        )
    return out


def fetch_feed(username):
    return parse_feed(_get(f"https://letterboxd.com/{username}/rss/"))


def member_rating_map(user):
    """The rating map the member last chose for a Letterboxd import, or the
    default straight divide-by-five."""
    for raw in (
        LetterboxdImport.objects.filter(user=user)
        .exclude(rating_map={})
        .values_list("rating_map", flat=True)
        .first(),
        PendingLetterboxdImport.objects.filter(claimed_by=user)
        .exclude(rating_map={})
        .values_list("rating_map", flat=True)
        .first(),
    ):
        if raw:
            return normalize_rating_map(raw)
    return dict(DEFAULT_RATING_MAP)


def _resolve(entry):
    if entry.tmdb_id:
        film = Film.objects.filter(tmdb_id=entry.tmdb_id).first()
        if film is not None:
            return film
        try:
            return sync_film(entry.tmdb_id)[0]
        except TMDBError:
            pass  # fall through to the title match the import uses
    return resolve_film(entry.title, entry.year)


def _on_synced(user, film):
    from tracking.models import TrackerEvent

    TrackerEvent.emit(
        user,
        TrackerEvent.Source.LETTERBOXD_SYNCED,
        format_html(
            "Logged {} from your Letterboxd.", format_html("<b>{}</b>", film.title)
        ),
        f"/f/{film.tmdb_id}/",
        subject=("film", film.pk),
        key=f"letterboxd_synced:{film.pk}",
    )


def _apply_one(user, entry, rating_map, *, pings):
    """Apply one entry. Returns ``"logged"``, ``"rerated"``, ``"unchanged"`` or
    ``"unresolved"``, and the film (or ``None``)."""
    from scoring.mutations import log_film

    film = _resolve(entry)
    if film is None:
        return "unresolved", None
    rating = rating_map.get(f"{entry.rating:.1f}") if entry.rating else None
    with transaction.atomic():
        existing = UserFilm.objects.filter(user=user, film=film).first()
        if existing is not None:
            if rating is None or (
                existing.rating is not None and float(existing.rating) == rating
            ):
                return "unchanged", film
            log_film(user, film, rating)  # a re-rate: no score event
            return "rerated", film
        log_film(user, film, rating, watch_date=entry.watched)
    _on_synced(user, film)
    if pings:
        from webhooks.delivery import fire_film_logged

        fire_film_logged(user, film, rating)
    return "logged", film


def apply_entries(conn, entries, *, deadline=None):
    """Apply every entry newer than the connection's cursor, oldest first, and
    move the cursor. The first sync takes the whole feed and, like an export
    import, pings no webhooks: a burst of history is not news. With a
    ``deadline`` (``time.monotonic()``) it stops when time runs out and leaves
    ``last_synced_at`` empty, so the next hourly run finishes the feed."""
    first = conn.last_entry_at is None
    user = conn.user
    rating_map = member_rating_map(user)
    todo = sorted(
        (e for e in entries if first or e.published > conn.last_entry_at),
        key=lambda e: e.published,
    )
    result = SyncResult()
    cursor = conn.last_entry_at
    for entry in todo:
        if deadline is not None and time.monotonic() > deadline:
            result.complete = False
            break
        outcome, film = _apply_one(user, entry, rating_map, pings=not first)
        if outcome == "logged":
            result.logged.append(film.pk)
        elif outcome == "rerated":
            result.rerated += 1
        elif outcome == "unchanged":
            result.unchanged += 1
        else:
            result.unresolved += 1
        cursor = entry.published
    conn.last_entry_at = cursor
    conn.films_synced += len(result.logged)
    conn.last_run_film_ids = result.logged
    conn.last_synced_at = timezone.now() if result.complete else None
    conn.status = LetterboxdConnection.Status.ACTIVE
    conn.not_found_runs = 0
    conn.last_error = ""
    conn.save()
    return result


def sync_connection(conn):
    """One scheduled run for one member: one GET, then ``apply_entries``.
    Returns the ``SyncResult``, or ``None`` when the feed could not be read
    (recorded on the row; a third 404 in a row marks it broken)."""
    if conn.status != LetterboxdConnection.Status.ACTIVE:
        return None
    try:
        entries = fetch_feed(conn.username)
    except FeedError as exc:
        conn.last_synced_at = timezone.now()  # once a day, success or not
        conn.last_error = str(exc)[:200]
        if isinstance(exc, FeedNotFoundError):
            conn.not_found_runs += 1
            if conn.not_found_runs >= LetterboxdConnection.BROKEN_AFTER:
                conn.status = LetterboxdConnection.Status.BROKEN
        conn.save(
            update_fields=["last_synced_at", "last_error", "not_found_runs", "status"]
        )
        return None
    started = timezone.now()
    result = apply_entries(conn, entries)
    if result.logged:
        _tell(conn.user, result.logged, started)
    return result


def _tell(user, film_ids, started):
    """The toast and the score-moved email (accounts.mail_sync), from the
    ledger items this run wrote; best-effort: a notification hiccup must never
    fail the sync that already happened."""
    import logging

    from scoring.scoring import user_score

    from .mail_sync import gains_since, notify

    try:
        notify(user, film_ids, gains_since(user, started), user_score(user)[0])
    except Exception:
        logging.getLogger(__name__).exception(
            "score-moved notification failed for user %s", user.pk
        )


def check_username(raw_username):
    """Read a username's feed once to check it is a usable Letterboxd diary.
    Returns ``(username, entries)``; raises ``ConnectError`` with the sentence
    to show."""
    username = normalize_username(raw_username)
    if not username:
        raise ConnectError(BAD_USERNAME)
    try:
        entries = fetch_feed(username)
    except FeedNotFoundError as exc:
        raise ConnectError(NOT_FOUND) from exc
    except FeedError as exc:
        raise ConnectError(UNREACHABLE) from exc
    if not entries:
        raise ConnectError(NOT_FOUND)
    return username, entries


_REQUEST = object()  # connect()'s default: the request's time budget


def connect(user, raw_username, *, budget=_REQUEST):
    """Connect ``user`` to a Letterboxd username: read the feed once to check
    it, save the connection and run the first sync from that same read
    (inside ``budget`` seconds; ``None`` for no limit, off the request).
    Raises ``ConnectError`` with the sentence to show. Returns
    ``(connection, SyncResult)``."""
    username, entries = check_username(raw_username)
    conn, _ = LetterboxdConnection.objects.update_or_create(
        user=user,
        defaults={
            "username": username,
            "status": LetterboxdConnection.Status.ACTIVE,
            "connected_at": timezone.now(),
            "last_synced_at": None,
            "last_entry_at": None,
            "last_error": "",
            "not_found_runs": 0,
            "films_synced": 0,
            "last_run_film_ids": [],
        },
    )
    if budget is _REQUEST:
        budget = CONNECT_BUDGET_SECONDS
    deadline = None if budget is None else time.monotonic() + budget
    result = apply_entries(conn, entries, deadline=deadline)
    return conn, result


def disconnect(user):
    """Forget the member's Letterboxd username. Films already synced stay."""
    LetterboxdConnection.objects.filter(user=user).delete()


def _connect_thread(user_id, username):
    from django.contrib.auth import get_user_model
    from django.db import close_old_connections

    close_old_connections()
    try:
        user = get_user_model().objects.get(pk=user_id)
        connect(user, username, budget=None)
    except Exception:  # a guest's feed gone by sign-up: nothing to connect
        import logging

        logging.getLogger(__name__).info(
            "Letterboxd connect at sign-up failed for user %s", user_id
        )
    finally:
        close_old_connections()


def start_connect(user, username):
    """Connect a username a guest stashed, now that they have an account: on
    a daemon thread, so the sign-up never waits on Letterboxd. The whole feed
    is synced (no time budget off the request)."""
    threading.Thread(
        target=_connect_thread, args=(user.pk, username), daemon=True
    ).start()


def projected_standing(entries):
    """Where a feed's films would stand against the canon (matched by TMDB
    id), for the landing page to say what a username is worth before there is
    an account: ``scoring.canon_standing`` — ``seen`` canon films, ``score`` —
    the same figures an uploaded export is projected with."""
    from scoring.scoring import canon_standing, get_canon_index

    idx = get_canon_index()
    ids = {e.tmdb_id for e in entries if e.tmdb_id}
    held = Film.objects.filter(tmdb_id__in=ids).values_list("pk", flat=True)
    return canon_standing({pk for pk in held if pk in idx["canon_film_ids"]}, idx=idx)
