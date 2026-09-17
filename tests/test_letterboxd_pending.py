"""A guest's Letterboxd export, imported BEFORE they have an account.

``/onboarding`` step 4 lets a visitor upload their export while still anonymous.
The zip is parsed on the spot and parked as a ``PendingLetterboxdImport`` (one
JSON payload, no archive kept); the browser holds only the token. At sign-up
``apply_guest_import`` claims the token and starts the very same ``run_import``
the ``/settings`` upload uses, fed from the JSON. These tests cover the stash
endpoint, the round-trip of the payload, the claim (single-use, idempotent,
user-bound), the sign-up flush handing back the run's id, and the sweeper.
"""

import io
import json
import zipfile
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from accounts.letterboxd import (
    claim_pending,
    deserialize_parsed,
    parse_export,
    parse_lists,
    projected_score,
    run_import,
    serialize_parsed,
    stash_pending,
)
from accounts.models import LetterboxdImport, PendingLetterboxdImport, UserFilm
from catalog.views import apply_guest_import
from tests.factories import CollectionFilmFactory, FilmFactory, UserFactory


def _zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


_DIARY = (
    "Date,Name,Year,Letterboxd URI,Rating,Rewatch,Tags,Watched Date\n"
    "2024-01-05,Heat,1995,https://boxd.it/a,4.5,,,2024-01-04\n"
    "2024-02-01,Kids,1995,https://boxd.it/b,,,,2024-01-31\n"
)
_LIST = (
    "Date,Name,Tags,URL,Description\n"
    "2024-03-01,Crime Night,,https://boxd.it/l1,Loud ones\n"
    "\n"
    "Position,Name,Year,URL,Description\n"
    "1,Heat,1995,https://boxd.it/a,\n"
)


def _export():
    return _zip({"diary.csv": _DIARY, "lists/crime-night.csv": _LIST})


# ---------------------------------------------------------------- payload ----


def test_parsed_payload_round_trips():
    films = parse_export(_export())
    lists = parse_lists(_export())
    payload = serialize_parsed(films, lists)
    # JSON-safe: the date became a string
    assert payload["films"][0]["watched_date"] == "2024-01-04"
    back_films, back_lists = deserialize_parsed(payload)
    assert back_films == films
    assert back_lists == lists


def test_deserialize_skips_garbage_rows():
    films, lists = deserialize_parsed(
        {
            "films": [{"title": "Ok", "watched_date": "not-a-date"}, "junk", {}],
            "lists": ["x"],
        }
    )
    assert len(films) == 1
    assert films[0]["watched_date"] is None
    assert lists == []


# ------------------------------------------------------------------ stash ----


@pytest.mark.django_db
def test_stash_parses_and_keeps_only_json():
    row = stash_pending(_export(), {"4.5": 0.9})
    assert row.film_count == 2
    assert row.list_count == 1
    assert row.payload["films"][0]["title"] == "Heat"
    assert row.rating_map == {"4.5": 0.9}
    assert row.claimed_by is None
    assert len(row.token) >= 32


@pytest.mark.django_db
def test_stash_endpoint_is_public_and_returns_token(client):
    cache.clear()
    upload = io.BytesIO(_export())
    upload.name = "export.zip"
    resp = client.post(
        "/onboarding/letterboxd/stash/", {"file": upload, "rating_map": "{}"}
    )
    assert resp.status_code == 200
    j = resp.json()
    assert j["ok"] is True
    assert j["films"] == 2 and j["lists"] == 1
    assert PendingLetterboxdImport.objects.filter(token=j["token"]).exists()


@pytest.mark.django_db
def test_stash_endpoint_rejects_a_bad_zip(client):
    cache.clear()
    upload = io.BytesIO(b"not a zip")
    upload.name = "export.zip"
    resp = client.post("/onboarding/letterboxd/stash/", {"file": upload})
    assert resp.status_code == 400
    assert resp.json()["ok"] is False
    assert PendingLetterboxdImport.objects.count() == 0


@pytest.mark.django_db
def test_stash_endpoint_rate_limits_per_ip(client, monkeypatch):
    cache.clear()
    monkeypatch.setattr("accounts.onboarding._STASH_PER_IP_PER_HOUR", 1)
    for expected in (200, 429):
        upload = io.BytesIO(_export())
        upload.name = "export.zip"
        resp = client.post("/onboarding/letterboxd/stash/", {"file": upload})
        assert resp.status_code == expected


# ------------------------------------------------------------------ claim ----


@pytest.mark.django_db
def test_claim_is_single_use_idempotent_and_user_bound(monkeypatch):
    started = []
    monkeypatch.setattr(
        "accounts.letterboxd.start_import",
        lambda user, **kw: (
            started.append(kw) or LetterboxdImport.objects.create(user=user)
        ),
    )
    row = stash_pending(_export())
    owner, other = UserFactory(), UserFactory()

    run = claim_pending(owner, row.token)
    assert run is not None and run.user == owner
    assert started[0]["parsed"] == row.payload
    row.refresh_from_db()
    assert row.claimed_by == owner and row.import_row == run

    # again by the same user: same run back, nothing new started
    assert claim_pending(owner, row.token) == run
    assert len(started) == 1
    # someone else with the token gets nothing
    assert claim_pending(other, row.token) is None
    # nonsense tokens get nothing
    assert claim_pending(owner, "nope") is None
    assert claim_pending(owner, None) is None


@pytest.mark.django_db
def test_claimed_payload_runs_through_the_real_importer(monkeypatch):
    heat = FilmFactory(title="Heat")
    kids = FilmFactory(title="Kids")
    by_title = {"heat": heat, "kids": kids}
    monkeypatch.setattr(
        "accounts.letterboxd.resolve_film",
        lambda title, year: by_title.get(title.lower()),
    )
    user = UserFactory()
    row = stash_pending(_export(), {"4.5": 0.9})
    imp = LetterboxdImport.objects.create(user=user)

    run_import(imp.pk, rating_map=row.rating_map, parsed=row.payload)

    imp.refresh_from_db()
    assert imp.status == LetterboxdImport.Status.COMPLETED
    assert imp.imported == 2
    assert UserFilm.objects.filter(user=user, film=heat).exists()
    assert UserFilm.objects.filter(user=user, film=kids).exists()
    assert imp.lists_imported == 1


@pytest.mark.django_db
def test_sign_up_flush_claims_the_token(client, monkeypatch):
    monkeypatch.setattr(
        "accounts.letterboxd.start_import",
        lambda user, **kw: LetterboxdImport.objects.create(user=user),
    )
    row = stash_pending(_export())
    user = UserFactory()
    client.force_login(user)
    resp = client.post(
        "/guest/import/",
        data={"films": {}, "goals": [], "lb_token": row.token},
        content_type="application/json",
    )
    assert resp.status_code == 200
    j = resp.json()
    row.refresh_from_db()
    assert row.claimed_by == user
    assert j["lb_import_id"] == row.import_row_id


@pytest.mark.django_db
def test_apply_guest_import_survives_a_claim_failure(monkeypatch):
    def boom(user, token):
        raise RuntimeError("db hiccup")

    monkeypatch.setattr("accounts.letterboxd.claim_pending", boom)
    user = UserFactory()
    # must not raise — the rest of the sign-up already succeeded
    result = apply_guest_import(
        user, films={}, goals=[], paired=False, answers={}, lb_token="whatever"
    )
    assert result == (0, 0)


# ------------------------------------------------------------------ purge ----


@pytest.mark.django_db
def test_purge_sweeps_stale_rows_and_spares_fresh_ones():
    from django.core.management import call_command

    fresh = stash_pending(_export())
    stale = stash_pending(_export())
    PendingLetterboxdImport.objects.filter(pk=stale.pk).update(
        created_at=timezone.now()
        - timedelta(days=PendingLetterboxdImport.UNCLAIMED_TTL_DAYS + 1)
    )
    spent = stash_pending(_export())
    PendingLetterboxdImport.objects.filter(pk=spent.pk).update(
        claimed_by=UserFactory(), claimed_at=timezone.now() - timedelta(days=2)
    )

    call_command("purge_pending_letterboxd_imports")

    ids = set(PendingLetterboxdImport.objects.values_list("pk", flat=True))
    assert fresh.pk in ids
    assert stale.pk not in ids
    assert spent.pk not in ids


# ------------------------------------------------------------- status/score ----


@pytest.mark.django_db
def test_status_reports_score_only_once_completed(client):
    user = UserFactory()
    client.force_login(user)
    imp = LetterboxdImport.objects.create(
        user=user, status=LetterboxdImport.Status.RUNNING
    )
    j = client.get(f"/settings/letterboxd/import/{imp.pk}/status/").json()
    assert j["score"] is None and j["pct"] is None

    imp.status = LetterboxdImport.Status.COMPLETED
    imp.save(update_fields=["status"])
    j = client.get(f"/settings/letterboxd/import/{imp.pk}/status/").json()
    assert j["score"] == "0.00"  # fmt_points: two decimals, always
    assert j["pct"].endswith("%")
    assert j["standing"]["seen"] == 0 and j["standing"]["completed"] == []


# --------------------------------------------------------- projected score ----


@pytest.mark.django_db
def test_projected_score_matches_the_canon_locally():
    from datetime import date

    from scoring.scoring import bump_canon_version, get_canon_index

    heat = FilmFactory(title="Heat", release_date=date(1995, 12, 15))
    CollectionFilmFactory(film=heat)  # in the canon → worth √1 = 1.00
    FilmFactory(title="Kids", release_date=date(1995, 7, 28))  # not in the canon → 0
    bump_canon_version()

    row = stash_pending(_export())
    st = projected_score(row.payload)
    assert st["matched"] == 1  # Heat matched by title+year; Kids isn't canon
    assert st["seen"] == 1 and st["canon_total"] == 1
    # fmt_points-formatted, and equal to Heat's canon value
    assert float(st["score"].replace(",", "")) == pytest.approx(
        get_canon_index()["value"][heat.id], abs=0.005
    )
    # Heat is the only film in its collection, so that collection is complete
    assert [c["name"] for c in st["completed"]]
    assert st["collections_total"] >= 1


@pytest.mark.django_db
def test_stash_endpoint_returns_the_projected_score(client):
    cache.clear()
    upload = io.BytesIO(_export())
    upload.name = "export.zip"
    j = client.post("/onboarding/letterboxd/stash/", {"file": upload}).json()
    assert j["ok"] is True
    assert j["score"] == "0.00"  # nothing in the canon in this DB
    assert j["pct"].endswith("%")
    assert j["canon_films"] == 0
    assert j["standing"]["completed"] == []
    assert j["standing"]["max_score"] == "0.00"


@pytest.mark.django_db
def test_discard_pending_deletes_an_unclaimed_stash():
    """Reset on the Letterboxd step throws the parked export away, so it can
    never be claimed at sign-up."""
    from accounts.letterboxd import discard_pending
    from accounts.models import PendingLetterboxdImport

    row = PendingLetterboxdImport.objects.create(
        token=PendingLetterboxdImport.new_token(), payload={"films": []}
    )
    assert discard_pending(row.token) is True
    assert not PendingLetterboxdImport.objects.filter(pk=row.pk).exists()


@pytest.mark.django_db
def test_discard_pending_leaves_a_claimed_stash_alone(django_user_model):
    """A claimed row belongs to a real import run and is never deleted."""
    from accounts.letterboxd import discard_pending
    from accounts.models import PendingLetterboxdImport

    user = django_user_model.objects.create_user(email="claimed@example.com")
    row = PendingLetterboxdImport.objects.create(
        token=PendingLetterboxdImport.new_token(),
        payload={"films": []},
        claimed_by=user,
    )
    assert discard_pending(row.token) is False
    assert PendingLetterboxdImport.objects.filter(pk=row.pk).exists()


@pytest.mark.django_db
def test_discard_endpoint_is_public_and_never_errors(client):
    """The endpoint answers OK for an unknown token rather than wedging the UI."""
    resp = client.post(
        "/onboarding/letterboxd/discard/",
        data=json.dumps({"token": "not-a-real-token"}),
        content_type="application/json",
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True, "discarded": False}
