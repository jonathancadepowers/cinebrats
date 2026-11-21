"""Letterboxd data-export import — the single write path.

A member exports their data from ``letterboxd.com/user/exportdata/`` and
uploads the resulting zip on ``/settings``. This module parses the export,
resolves each film against TMDB (local canon first, TMDB search as a
fallback), and logs it for the member via ``scoring.mutations.log_film`` — the
same write path every other log goes through, so scores/badges/completion all
recompute correctly.

A film the member has already logged in CineBrats is left untouched (the
CineBrats rating wins) — that one's a genuine skip. A film watched but never
rated on Letterboxd IS still imported (so it counts as seen and, if it's in
the canon, still raises the member's score) — it's just logged with no
rating, exactly as if they'd never rated it here, rather than guessing one.
Both cases are recorded on the ``LetterboxdImport`` row (``skipped_rows``,
each tagged with a ``reason``) so the member can download a CSV afterward —
for the already-logged case to see what was left alone, for the no-rating
case as a follow-up list of films worth rating themselves.

The export also carries every list the member CREATED on Letterboxd (never
their liked/saved lists) under ``lists/<name>.csv`` — one file per list. Each
becomes a matching CineBrats ``tracks.Track`` (``tracks.services``), films
added in the same order the list had them, via ``parse_lists``/
``_parse_one_list`` below and the second phase of ``run_import``.

Runs on a daemon thread, same in-process pattern as the auteur-sources /
auteur-article tooling — no reaper yet, so a dyno restart mid-run kills it.
"""

import csv
import io
import json
import re
import threading
import unicodedata
import zipfile
from datetime import datetime

from django.db import close_old_connections, transaction
from django.utils import timezone

from catalog.models import Film
from catalog.tmdb import TMDBError, search_movie, sync_film

from .models import LetterboxdImport, PendingLetterboxdImport, UserFilm

# The three export CSVs that carry what we need. ``diary.csv`` is the richest
# (rating + an actual watched date, and can hold rewatches); ``ratings.csv``
# and ``watched.csv`` fill in films the diary doesn't cover.
_DIARY = "diary.csv"
_RATINGS = "ratings.csv"
_WATCHED = "watched.csv"

# Letterboxd's fixed star scale (0.5–5.0 in half-star steps) and the default
# mapping onto CineBrats' 0–1 resonance scale — a straight divide-by-5. The
# member can override any of these on the "Configure Rating Mapping" step;
# whatever they submit is normalized back onto this exact key set (see
# ``normalize_rating_map``) before it ever reaches the import.
RATING_STEPS = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0]
DEFAULT_RATING_MAP = {f"{s:.1f}": round(s / 5.0, 2) for s in RATING_STEPS}

# Why a film is called out on the CSV report — drives both the progress
# counters and the human-readable reason column in the download.
REASON_ALREADY_LOGGED = "already_logged"  # a real skip — CineBrats data wins
REASON_NO_RATING = "no_rating"  # imported anyway, just with no rating
_REASON_LABELS = {
    REASON_ALREADY_LOGGED: "Already logged on CineBrats — Letterboxd data ignored",
    REASON_NO_RATING: "Imported with no rating — rate it on CineBrats if you'd like",
}


class LetterboxdImportError(Exception):
    """The zip isn't a usable Letterboxd export."""


def normalize_rating_map(raw):
    """A full, validated 10-entry rating map (string star value -> CineBrats
    0–1 float) built from arbitrary client-submitted JSON. Every one of the 10
    star values is always present: the client's own value when it parses to a
    number and clamps into [0, 1], the built-in default otherwise. Never
    trusts the client for the key set — an unknown key is simply ignored."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except (TypeError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    out = {}
    for key, default in DEFAULT_RATING_MAP.items():
        try:
            value = round(min(max(float(data.get(key)), 0.0), 1.0), 2)
        except (TypeError, ValueError):
            value = default
        out[key] = value
    return out


# What an import is allowed to bring over, and who wins when the export and
# CineBrats disagree. Everything is ON and "keep what's already here" by
# default: an import must never quietly overwrite work done in CineBrats, and
# a member who wants the export to win says so explicitly.
KEEP, LETTERBOXD = "keep", "letterboxd"
DEFAULT_IMPORT_OPTIONS = {
    "films": True,  # logged films at all (the ratings ride along)
    "ratings": True,  # bring the star rating, mapped through rating_map
    "watch_dates": True,  # bring the diary date as UserFilm.watch_date
    "lists": True,  # turn Letterboxd lists into Tracks
    # Per-kind conflict policy, itemised so a member can take ratings from the
    # export while keeping the watch dates they have already corrected here.
    "conflict_ratings": KEEP,
    "conflict_watch_dates": KEEP,
    # None = every list in the export. Otherwise the titles to include.
    "list_titles": None,
}


def normalize_import_options(raw):
    """A full, validated options dict from arbitrary client JSON — same
    discipline as ``normalize_rating_map``: every key is always present, the
    client's value is used only when it is of the right shape, and an unknown
    key is ignored. Never trusts the client for the key set."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except (TypeError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    out = dict(DEFAULT_IMPORT_OPTIONS)
    for key in ("films", "ratings", "watch_dates", "lists"):
        if key in data:
            out[key] = bool(data.get(key))
    for key in ("conflict_ratings", "conflict_watch_dates"):
        if data.get(key) in (KEEP, LETTERBOXD):
            out[key] = data[key]
    titles = data.get("list_titles")
    if isinstance(titles, list):
        # Cap the count and the length of each: this is client-supplied text
        # used only for matching, never rendered as markup.
        out["list_titles"] = [str(t)[:200] for t in titles[:500]]
    return out


def _read_csv(zf, name):
    try:
        raw = zf.read(name)
    except KeyError:
        return []
    text = raw.decode("utf-8-sig", errors="replace")
    return list(csv.DictReader(io.StringIO(text)))


def _parse_rating(raw):
    try:
        r = float((raw or "").strip())
    except ValueError:
        return None
    return r if 0 < r <= 5 else None


def _parse_year(raw):
    raw = (raw or "").strip()
    return int(raw) if raw.isdigit() else None


def _parse_date(raw):
    raw = (raw or "").strip()
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None


def parse_export(zip_bytes):
    """Merge diary/ratings/watched rows into one record per film, keyed by
    (title, year) — NOT the Letterboxd URI: diary.csv mints a fresh short link
    per *log entry*, while ratings.csv/watched.csv use the film's own canonical
    link, so the same film carries different URIs across files. Returns a list
    of ``{title, year, rating, watched_date}`` dicts — ``rating`` is the
    Letterboxd 0.5–5.0 star value or ``None``; ``watched_date`` is the earliest
    diary entry for that film, or ``None``."""
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            diary = _read_csv(zf, _DIARY)
            ratings = _read_csv(zf, _RATINGS)
            watched = _read_csv(zf, _WATCHED)
    except zipfile.BadZipFile as exc:
        raise LetterboxdImportError(
            "That doesn't look like a valid zip file — try exporting again from "
            "letterboxd.com/user/exportdata/."
        ) from exc

    if not diary and not ratings and not watched:
        raise LetterboxdImportError(
            "No diary, ratings, or watched entries were found in that zip — "
            "make sure it's the export from letterboxd.com/user/exportdata/."
        )

    films = {}

    def _key(row):
        return ((row.get("Name") or "").strip().lower(), row.get("Year") or "")

    def _ensure(row):
        k = _key(row)
        rec = films.get(k)
        if rec is None:
            rec = {
                "title": (row.get("Name") or "").strip(),
                "year": _parse_year(row.get("Year")),
                "rating": None,
                "watched_date": None,
            }
            films[k] = rec
        return rec

    for row in watched:
        _ensure(row)

    for row in ratings:
        rec = _ensure(row)
        r = _parse_rating(row.get("Rating"))
        if r is not None:
            rec["rating"] = r

    for row in diary:
        rec = _ensure(row)
        r = _parse_rating(row.get("Rating"))
        if r is not None:
            rec["rating"] = r
        wd = _parse_date(row.get("Watched Date") or row.get("Date"))
        if wd and (rec["watched_date"] is None or wd < rec["watched_date"]):
            rec["watched_date"] = wd

    return [f for f in films.values() if f["title"]]


_LISTS_PREFIX = "lists/"


def _parse_one_list(text):
    """One ``lists/<name>.csv`` entry, as
    ``{"title", "description", "films": [{"title", "year"}, ...]}`` — or
    ``None`` if it doesn't look like a real list.

    A list file is THREE things in one CSV: a version banner
    ("Letterboxd list export v7"), a one-row metadata block describing the list
    (``Date,Name,Tags,URL,Description``), then the films
    (``Position,Name,Year,URL,Description``), separated by blank lines.

    It is parsed as a single CSV rather than split on a blank line, because a
    list's own Description is a quoted field that may itself CONTAIN blank
    lines — splitting on the first one cut a real export's longest list in half
    and yielded no films at all. csv.reader understands quoted newlines; a
    regex over the raw text cannot. Header rows are then found by their
    contents, which also skips the banner without matching its wording (the
    version in it will change again)."""
    rows = list(csv.reader(io.StringIO(text)))
    meta_at = films_at = None
    for i, row in enumerate(rows):
        is_films = "Position" in row and "Name" in row
        if meta_at is None and "Name" in row and not is_films:
            meta_at = i
        elif is_films:
            films_at = i
            break
    if meta_at is None or meta_at + 1 >= len(rows):
        return None
    meta = dict(zip(rows[meta_at], rows[meta_at + 1]))
    title = (meta.get("Name") or "").strip()
    if not title:
        return None
    films = []
    if films_at is not None:
        header = rows[films_at]
        for row in rows[films_at + 1 :]:
            if not row:
                continue
            rec = dict(zip(header, row))
            name = (rec.get("Name") or "").strip()
            if name:
                films.append({"title": name, "year": _parse_year(rec.get("Year"))})
    return {
        "title": title,
        "description": (meta.get("Description") or "").strip(),
        "films": films,
    }


def parse_lists(zip_bytes):
    """Every list the member CREATED on Letterboxd (never liked/saved lists),
    as a list of ``{"title", "description", "films"}`` dicts (see
    ``_parse_one_list``). A missing or empty ``lists/`` folder — normal for an
    export predating Letterboxd's lists feature, or a member with no lists —
    simply yields nothing; it is never an error."""
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            names = sorted(
                n
                for n in zf.namelist()
                if n.startswith(_LISTS_PREFIX) and n.lower().endswith(".csv")
            )
            out = []
            for name in names:
                text = zf.read(name).decode("utf-8-sig", errors="replace")
                parsed = _parse_one_list(text)
                if parsed:
                    out.append(parsed)
            return out
    except zipfile.BadZipFile:
        return []


def serialize_parsed(films, lists):
    """The output of ``parse_export`` + ``parse_lists`` as one JSON-safe dict —
    what a ``PendingLetterboxdImport`` stores. Only ``watched_date`` needs
    converting (a ``date`` → ISO string); everything else is already plain."""
    return {
        "films": [
            {
                "title": f["title"],
                "year": f["year"],
                "rating": f["rating"],
                "watched_date": f["watched_date"].isoformat()
                if f["watched_date"]
                else None,
            }
            for f in films
        ],
        "lists": lists,
    }


def deserialize_parsed(payload):
    """Inverse of ``serialize_parsed``: ``(films, lists)`` in the exact shape
    ``run_import`` consumes. Tolerant of a malformed row (skipped) so a stored
    payload can never crash the import that claims it."""
    films = []
    for f in (payload or {}).get("films") or []:
        if not isinstance(f, dict) or not f.get("title"):
            continue
        wd = f.get("watched_date")
        try:
            wd = datetime.fromisoformat(wd).date() if wd else None
        except (TypeError, ValueError):
            wd = None
        films.append(
            {
                "title": str(f["title"]),
                "year": f.get("year"),
                "rating": f.get("rating"),
                "watched_date": wd,
            }
        )
    lists = [
        lst
        for lst in ((payload or {}).get("lists") or [])
        if isinstance(lst, dict) and lst.get("title")
    ]
    return films, lists


def _norm_title(s):
    """Casefolded, accent- and punctuation-free title, for comparing candidates."""
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    s = s.lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _best_hit(hits, title, year):
    """The best-scoring TMDB search hit for (title, year), or ``None`` if
    nothing looks like a real match. Deliberately simpler than the AI
    pipeline's resolver — Letterboxd titles are already TMDB-adjacent, so exact
    (or year-close) title matches are enough."""
    want = _norm_title(title)
    best, best_score = None, 0.0
    for hit in hits:
        cand = _norm_title(hit.get("title"))
        orig = _norm_title(hit.get("original_title"))
        score = 0.0
        if want and want in (cand, orig):
            score += 100
        elif want and (cand.startswith(want) or orig.startswith(want)):
            score += 25
        else:
            continue  # not even a loose match — never guess
        release_year = (hit.get("release_date") or "")[:4]
        if year and release_year.isdigit():
            score -= abs(int(release_year) - year) * 5
        score += (hit.get("popularity") or 0) * 0.001
        if score > best_score:
            best, best_score = hit, score
    return best


def resolve_film(title, year):
    """The canon ``Film`` for (title, year) — a local match first (no TMDB call
    needed for anything already in the DB), else a TMDB search + sync. Returns
    ``None`` if nothing convincing is found."""
    local = Film.objects.filter(title__iexact=title)
    if year:
        local = local.filter(release_date__year=year)
    match = local.first()
    if match:
        return match

    try:
        hits = search_movie(title, year)
    except TMDBError:
        return None
    hit = _best_hit(hits, title, year)
    if not hit:
        return None
    try:
        film, _created = sync_film(hit["id"])
    except TMDBError:
        return None
    return film


def _set_progress(pk, **fields):
    LetterboxdImport.objects.filter(pk=pk).update(**fields)


def _skip_row(rec, reason):
    return {
        "title": rec["title"],
        "year": rec["year"],
        "letterboxd_rating": rec["rating"],
        "letterboxd_watched_date": rec["watched_date"].isoformat()
        if rec["watched_date"]
        else "",
        "reason": reason,
    }


def _merge_existing(user, film, existing, cine_rating, watch, opts, log_film):
    """Apply the export to a film the member ALREADY has here, honouring the
    per-kind conflict policy. Returns True if anything actually changed.

    "Keep" never overwrites a value that is already set, but it does FILL a
    blank one — the export supplying a rating the member never gave here isn't
    a conflict, it's new information. Only a real disagreement is governed by
    the policy."""
    changed = False
    # Rating. Re-rating routes through the scoring service so the ledger and
    # the cached score move with it.
    if cine_rating is not None:
        blank = existing.rating is None
        wins = opts["conflict_ratings"] == LETTERBOXD
        if blank or (wins and float(existing.rating) != float(cine_rating)):
            log_film(user, film, cine_rating)
            changed = True
    # Watch date. NOT a scoring event (see the two-date rule), so it is written
    # straight to the row rather than through the service.
    if watch:
        blank = existing.watch_date is None
        wins = opts["conflict_watch_dates"] == LETTERBOXD
        if blank or (wins and existing.watch_date != watch):
            existing.watch_date = watch
            existing.save(update_fields=["watch_date"])
            changed = True
    return changed


def _import_lists(import_id, user, lists):
    """Second phase of ``run_import``: turn every parsed Letterboxd list into
    a matching ``tracks.Track``. Matched by title against the user's existing
    Tracks first, so a re-import reuses rather than duplicates one. Best-
    effort against the ``tracks`` app's caps (``TrackError``) — hitting the
    per-user cap stops any further new Track from being created; hitting a
    single Track's per-track film cap just stops adding to that one and
    moves on to the next list. Returns the number of Tracks created/matched."""
    from tracks.models import Track
    from tracks.services import TrackError, add_film, create_track

    lists_imported = 0
    tracks_capped = False
    for li, lst in enumerate(lists, start=1):
        if not tracks_capped:
            track = Track.objects.filter(user=user, title__iexact=lst["title"]).first()
            if track is None:
                try:
                    track = create_track(
                        user,
                        lst["title"],
                        description=lst["description"],
                        # Unranked. A Letterboxd export gives NO ranked flag —
                        # every list, ordered or not, exports sequential
                        # Positions starting at 1 — so importing them all as
                        # ranked put numbers down the side of lists that were
                        # never rankings. The order still comes across (it is
                        # kept in TrackFilm.position), so a member who did
                        # import a real ranking just ticks "Ranked order" on
                        # that track and the numbering is already right.
                        is_ranked=False,
                    )
                except TrackError:
                    tracks_capped = True
                    track = None
            if track is not None:
                lists_imported += 1
                # Additive only: an import never removes a film the member put
                # in a Track themselves.
                for frec in lst["films"]:
                    film = resolve_film(frec["title"], frec["year"])
                    if film is None:
                        continue
                    try:
                        add_film(track, film=film)
                    except TrackError:
                        break  # this track's film cap is full — move on

        if li % 2 == 0 or li == len(lists):
            _set_progress(
                import_id,
                lists_processed=li,
                lists_imported=lists_imported,
                step=f"Importing your Letterboxd lists… ({li} of {len(lists)})",
            )
    return lists_imported


def run_import(import_id, zip_bytes=None, rating_map=None, parsed=None, options=None):
    """Do the import. Callable directly (tests do this) or via ``_run_import``,
    its daemon-thread wrapper, which manages the connection lifecycle.
    ``rating_map`` should already be normalized (``normalize_rating_map``);
    the built-in default is used if omitted.

    Fed either by ``zip_bytes`` (the ``/settings`` upload) or by ``parsed`` —
    a ``serialize_parsed`` payload from a ``PendingLetterboxdImport`` a guest
    stashed before they had an account. Everything after parsing is identical."""
    from scoring.mutations import log_film as _log_film

    rating_map = rating_map or DEFAULT_RATING_MAP
    opts = dict(DEFAULT_IMPORT_OPTIONS, **(options or {}))

    try:
        _set_progress(
            import_id,
            status=LetterboxdImport.Status.RUNNING,
            started_at=timezone.now(),
            step="Reading your export…",
        )
        if parsed is not None:
            films, lists = deserialize_parsed(parsed)
        else:
            films = parse_export(zip_bytes)
            lists = parse_lists(zip_bytes)
        _set_progress(
            import_id, total=len(films), lists_total=len(lists), step="Matching films…"
        )

        skipped_rows = []
        imported = skipped = no_rating = unresolved = 0
        import_obj = LetterboxdImport.objects.get(pk=import_id)
        user = import_obj.user

        if not opts["films"]:
            films = []  # lists only — the member turned logged films off

        for i, rec in enumerate(films, start=1):
            film = resolve_film(rec["title"], rec["year"])
            has_rating = rec["rating"] is not None and opts["ratings"]
            cine_rating = rating_map[f"{rec['rating']:.1f}"] if has_rating else None
            watch = rec["watched_date"] if opts["watch_dates"] else None
            existing = (
                None
                if film is None
                else UserFilm.objects.filter(user=user, film=film).first()
            )
            if film is None:
                unresolved += 1
            elif existing is not None:
                # Already in CineBrats. What (if anything) the export is allowed
                # to overwrite is the member's call, per kind.
                changed = _merge_existing(
                    user, film, existing, cine_rating, watch, opts, _log_film
                )
                if changed:
                    imported += 1
                else:
                    skipped += 1
                    skipped_rows.append(_skip_row(rec, REASON_ALREADY_LOGGED))
            else:
                # log_date is left alone — an import IS a logging event, and it
                # happened now. The Letterboxd diary date is the WATCH date; a
                # row without one comes in with watch_date NULL ("seen, but I
                # don't remember when") rather than pretending it was today.
                _log_film(user, film, cine_rating, watch_date=watch or None)
                imported += 1
                if not has_rating:
                    no_rating += 1
                    skipped_rows.append(_skip_row(rec, REASON_NO_RATING))

            if i % 5 == 0 or i == len(films):
                _set_progress(
                    import_id,
                    processed=i,
                    imported=imported,
                    skipped=skipped,
                    no_rating=no_rating,
                    unresolved=unresolved,
                    step=f"Matching films… ({i} of {len(films)})",
                )

        if not opts["lists"]:
            lists = []
        elif opts["list_titles"] is not None:
            wanted = {t.strip().casefold() for t in opts["list_titles"]}
            lists = [x for x in lists if x["title"].strip().casefold() in wanted]
        lists_imported = _import_lists(import_id, user, lists) if lists else 0

        _set_progress(
            import_id,
            status=LetterboxdImport.Status.COMPLETED,
            finished_at=timezone.now(),
            processed=len(films),
            imported=imported,
            skipped=skipped,
            no_rating=no_rating,
            unresolved=unresolved,
            skipped_rows=skipped_rows,
            lists_total=len(lists),
            lists_processed=len(lists),
            lists_imported=lists_imported,
            step="Done.",
        )
    except LetterboxdImportError as exc:
        _set_progress(
            import_id,
            status=LetterboxdImport.Status.FAILED,
            finished_at=timezone.now(),
            error=str(exc),
        )
    except Exception as exc:
        _set_progress(
            import_id,
            status=LetterboxdImport.Status.FAILED,
            finished_at=timezone.now(),
            error=f"Something went wrong while importing: {exc}",
        )


def _run_import(import_id, zip_bytes, rating_map, parsed=None, options=None):
    """Thread body: manage the connection lifecycle around ``run_import``."""
    close_old_connections()
    try:
        run_import(import_id, zip_bytes, rating_map, parsed=parsed, options=options)
    finally:
        close_old_connections()


def start_import(user, zip_bytes=None, rating_map=None, parsed=None, options=None):
    """Create the progress row and kick off the worker thread. Returns the
    ``LetterboxdImport`` row (caller reports its pk for polling). ``rating_map``
    should already be normalized (``normalize_rating_map``), and ``options`` by
    ``normalize_import_options`` — omitted, both fall back to the defaults, which
    is the whole export with nothing here overwritten. Takes either the raw
    ``zip_bytes`` or a stashed ``parsed`` payload — see ``run_import``."""
    rating_map = rating_map or DEFAULT_RATING_MAP
    row = LetterboxdImport.objects.create(user=user, rating_map=rating_map)
    threading.Thread(
        target=_run_import,
        args=(row.pk, zip_bytes, rating_map, parsed, options),
        daemon=True,
    ).start()
    return row


# --- Guest path: stash now, import at sign-up ---------------------------------


def stash_pending(zip_bytes, rating_map=None):
    """Parse a guest's export and hold the result as a ``PendingLetterboxdImport``
    until they have an account to import it into. Parsing happens here, so a
    bad zip fails right away (``LetterboxdImportError``) and the archive itself
    is never stored — only the parsed JSON. Returns the new row; the caller
    hands its ``token`` to the browser and nothing else."""
    films = parse_export(zip_bytes)  # raises on an unusable zip
    lists = parse_lists(zip_bytes)
    return PendingLetterboxdImport.objects.create(
        token=PendingLetterboxdImport.new_token(),
        payload=serialize_parsed(films, lists),
        rating_map=rating_map or DEFAULT_RATING_MAP,
        film_count=len(films),
        list_count=len(lists),
    )


def projected_score(payload):
    """The standing a stashed export is worth, computed right now with no
    account and no TMDB call — see ``scoring.scoring.canon_standing`` for the
    shape. Points come only from the canon (``base_z = 0``), so a film we can't
    match locally is worth exactly what an unresolved film would be worth after
    a real import: 0.00. Titles are matched against the canon by case-
    insensitive title, preferring an exact year, then a year-less title match.
    ``matched`` is how many of the export's films landed in the canon."""
    from scoring.scoring import canon_standing, get_canon_index

    films, _lists = deserialize_parsed(payload)
    idx = get_canon_index()
    by_title_year, by_title = {}, {}
    rows = Film.objects.filter(id__in=idx["canon_film_ids"]).values_list(
        "id", "title", "release_date__year"
    )
    for fid, title, year in rows:
        key = (title or "").strip().lower()
        by_title_year[(key, year)] = fid
        by_title.setdefault(key, fid)
    seen = set()
    for f in films:
        key = (f["title"] or "").strip().lower()
        fid = by_title_year.get((key, f.get("year"))) or by_title.get(key)
        if fid is not None:
            seen.add(fid)
    standing = canon_standing(seen, idx=idx)
    standing["matched"] = len(seen)
    return standing


def stash_username(username, token=None):
    """Park a Letterboxd username a guest connected, until they have an
    account. Added to the guest's existing stash when ``token`` names an
    unclaimed one (so an export and a username travel as one token), else a
    new row with no export. Returns the row."""
    row = None
    if isinstance(token, str) and 0 < len(token) <= 64:
        row = PendingLetterboxdImport.objects.filter(
            token=token, claimed_by__isnull=True
        ).first()
    if row is None:
        row = PendingLetterboxdImport.objects.create(
            token=PendingLetterboxdImport.new_token(),
            payload=serialize_parsed([], []),
        )
    row.sync_username = username
    row.save(update_fields=["sync_username"])
    return row


def carry_username(row, old_token):
    """A new export stash takes over a username the guest connected first
    (under ``old_token``), and the username-only row it came from goes."""
    if not (isinstance(old_token, str) and 0 < len(old_token) <= 64):
        return
    old = PendingLetterboxdImport.objects.filter(
        token=old_token, claimed_by__isnull=True
    ).first()
    if old is None or not old.sync_username or old.pk == row.pk:
        return
    row.sync_username = old.sync_username
    row.save(update_fields=["sync_username"])
    if not (old.film_count or old.list_count):
        old.delete()


def discard_pending(token):
    """Throw away a parked export. Used when a guest resets the Letterboxd step
    to upload a different file: the parsed payload is deleted outright, so the
    old data can never be claimed at sign-up. An unknown or already-claimed
    token is left alone (claimed rows belong to a real import run). Returns
    True when a row was deleted."""
    if not token or not isinstance(token, str) or len(token) > 64:
        return False
    deleted, _ = PendingLetterboxdImport.objects.filter(
        token=token, claimed_by__isnull=True
    ).delete()
    return bool(deleted)


def claim_pending(user, token, *, start=True):
    """Hand a stashed export to the account that now exists. Single-use and
    idempotent: the row is locked, claimed by ``user`` and — when ``start`` —
    fed to ``start_import`` exactly as an upload would be; a repeat call with
    the same token (the same-browser flush re-running after a magic-link verify
    already did it) returns the run it created and starts nothing. A token
    claimed by a *different* user, or unknown, yields ``None``. Returns the
    ``LetterboxdImport`` row or ``None``."""
    if not token or not isinstance(token, str) or len(token) > 64:
        return None
    with transaction.atomic():
        row = (
            PendingLetterboxdImport.objects.select_for_update()
            .filter(token=token)
            .first()
        )
        if row is None:
            return None
        if row.claimed_by_id is not None:
            return row.import_row if row.claimed_by_id == user.pk else None
        row.claimed_by = user
        row.claimed_at = timezone.now()
        run = None
        # A row from /letterboxd/ may carry a username and no export at all:
        # then there is nothing to import, only a diary feed to connect.
        has_export = bool(row.film_count or row.list_count)
        if start and has_export:
            run = start_import(user, rating_map=row.rating_map, parsed=row.payload)
            row.import_row = run
        row.save(update_fields=["claimed_by", "claimed_at", "import_row"])
        username = row.sync_username
    if start and username:
        from .letterboxd_sync import start_connect

        start_connect(user, username)
    return run
