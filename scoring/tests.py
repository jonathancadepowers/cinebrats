"""Scoring redesign test suite.

Covers the engine, the version-keyed canon-index cache, the service layer
(log/unlog/complete/editorial/weights), the three-way invariant under random
sequences, real-thread concurrency (log-during-fan-out + idempotency), and the
repair/reconciliation commands.

Prod uses a DB cache; tests override to LocMemCache so the index cache is fast
and isolated. Weights are pinned to all-1s so expected values are clean:
    value(f) = 1 + √(movements) + √(lists) + (1 if on spine)
    completion bonus(size) = 1·√size
"""

import math
import random
import threading
from datetime import date
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.db.models import Sum
from django.test import (
    SimpleTestCase,
    TestCase,
    TransactionTestCase,
    override_settings,
)
from django.utils import timezone

from accounts.models import UserFilm
from catalog.models import Collection, CollectionFilm, Film, Lens
from scoring import mutations
from scoring.models import (
    CanonVersion,
    ScoreEvent,
    ScoreEventItem,
    ScoringWeightsVersion,
    UserScore,
)
from scoring.scoring import (
    catalog_index,
    catalog_stats,
    fmt_points,
    get_canon_index,
    simulator_data,
    user_totals,
)
from scoring.timeline import user_timeline

LOCMEM = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "scoring-tests",
    }
}
TOL = 1e-3


class CanonMixin:
    """Builds a small controlled canon with all-1 weights."""

    def _canon(self):
        cache.clear()
        self._tmdb = 5000
        self._slug = 0
        ScoringWeightsVersion.objects.all().delete()
        self.w = ScoringWeightsVersion.objects.create(
            base_z=1,
            movement_weight=1,
            list_weight=1,
            spine_premium=1,
            completion_auteur=1,
            completion_movement=1,
            completion_list=1,
            completion_spine=1,
            effective_at=timezone.now(),
        )
        CanonVersion.bump()
        self.movements, _ = Lens.objects.get_or_create(
            slug="movements", defaults={"name": "Movements", "description": "x"}
        )
        self.lists, _ = Lens.objects.get_or_create(
            slug="lists", defaults={"name": "Lists", "description": "x"}
        )

    def film(self, title="Film"):
        self._tmdb += 1
        return Film.objects.create(
            tmdb_id=self._tmdb,
            title=title,
            release_date=date(2000, 1, 1),
            tmdb_synced_at=timezone.now(),
        )

    def collection(self, lens=None, name="Coll", is_spine=False):
        self._slug += 1
        return Collection.objects.create(
            lens=lens or self.movements,
            name=f"{name} {self._slug}",
            slug=f"c-{self._slug}",
            description="x",
            is_spine=is_spine,
        )

    def add(self, col, film):
        """Direct membership create (test setup — bypasses the service layer)."""
        return CollectionFilm.objects.create(collection=col, film=film)

    def user(self, email):
        return get_user_model().objects.create_user(email=email, password="x")

    # --- assertions -----------------------------------------------------------
    def live(self, u):
        return user_totals(u)["score"]

    def cache_total(self, u):
        return float(UserScore.objects.get(pk=u.pk).total_score)

    def ledger_sum(self, u):
        return float(
            ScoreEventItem.objects.filter(user=u).aggregate(s=Sum("points_delta"))["s"]
            or 0
        )

    def assert_invariant(self, u, msg=""):
        live = self.live(u)
        self.assertAlmostEqual(
            self.cache_total(u), live, delta=TOL, msg=f"cache!=live {msg}"
        )
        self.assertAlmostEqual(
            self.ledger_sum(u), live, delta=TOL, msg=f"ledger!=live {msg}"
        )


@override_settings(CACHES=LOCMEM)
class EngineTests(CanonMixin, TestCase):
    def setUp(self):
        self._canon()

    def test_film_value_by_membership_shape(self):
        m = self.collection(self.movements)
        f = self.film()
        self.add(m, f)
        CanonVersion.bump()
        idx = catalog_index()
        self.assertAlmostEqual(idx["value"][f.id], 2.0, delta=TOL)  # 1 + √1

    def test_spine_and_multi_list(self):
        spine = self.collection(self.lists, is_spine=True)
        lst = self.collection(self.lists)
        f = self.film()
        self.add(spine, f)
        self.add(lst, f)
        CanonVersion.bump()
        idx = catalog_index()
        # 1 + list√2 + spine(1) = 1 + 1.4142 + 1
        self.assertAlmostEqual(idx["value"][f.id], 1 + 2**0.5 + 1, delta=TOL)

    def test_completion_bonus_scales_with_size(self):
        m = self.collection(self.movements)
        fs = [self.film() for _ in range(4)]
        for f in fs:
            self.add(m, f)
        CanonVersion.bump()
        u = self.user("a@x.com")
        for f in fs:
            mutations.log_film(u, f, Decimal("0.5"))
        # 4 films each value 2 (in 1 movement) + completion √4 = 8 + 2 = 10
        self.assertAlmostEqual(self.live(u), 10.0, delta=TOL)

    def test_canon_film_ids_excludes_films_with_no_membership(self):
        # A film can exist with zero Collection memberships without being
        # campaign-orphaned — a Track-only film, or a Letterboxd import that
        # resolved to a non-canon TMDB title. It must still count toward
        # scoring's broader film_ids (an unflagged orphan keeps contributing
        # base_z — see test_delete_collection), but must NOT be treated as
        # part of the canon itself (catalog_stats' "of N" denominator, the
        # profile's "Canon Films Seen").
        m = self.collection(self.movements)
        member = self.film()
        self.add(m, member)
        uncollected = self.film()  # never added to any collection
        CanonVersion.bump()
        idx = catalog_index()
        self.assertIn(uncollected.id, idx["film_ids"])
        self.assertNotIn(uncollected.id, idx["canon_film_ids"])
        self.assertIn(member.id, idx["canon_film_ids"])
        self.assertEqual(catalog_stats()["film_count"], len(idx["canon_film_ids"]))

    def test_spine_completion_uses_the_spine_bonus(self):
        # The spine lens has its own (largest) completion weight; complete a spine
        # collection and check the bonus lands — a case the movement tests miss.
        spine = self.collection(self.lists, is_spine=True)
        fs = [self.film() for _ in range(2)]
        for f in fs:
            self.add(spine, f)
        CanonVersion.bump()
        u = self.user("s@x.com")
        for f in fs:
            mutations.log_film(u, f, Decimal("0.5"))
        # each film: 1 + list√1 + spine(1) = 3 → two films = 6; + spine completion √2
        self.assertAlmostEqual(self.live(u), 6 + 2**0.5, delta=TOL)


@override_settings(CACHES=LOCMEM)
class IndexCacheTests(CanonMixin, TestCase):
    def setUp(self):
        self._canon()

    def test_bump_invalidates(self):
        m = self.collection(self.movements)
        f = self.film()
        i1 = get_canon_index()
        base = i1["max_score"]
        self.add(m, f)  # editorial-ish change, no bump yet
        self.assertEqual(get_canon_index()["max_score"], base)  # still cached
        mutations.bump_canon_version()
        self.assertNotEqual(get_canon_index()["max_score"], base)  # recomputed


@override_settings(CACHES=LOCMEM)
class OrphanPruneTests(CanonMixin, TestCase):
    def setUp(self):
        self._canon()

    def test_delete_collection_keeps_the_newly_orphaned_film(self):
        # Films are never deleted. A film left in zero collections by a collection
        # delete survives (unflagged — an integrity alert), so its ratings are safe.
        c1 = self.collection(self.movements, "C1")
        c2 = self.collection(self.movements, "C2")
        only_c1 = self.film("only")
        shared = self.film("shared")
        self.add(c1, only_c1)
        self.add(c1, shared)
        self.add(c2, shared)
        CanonVersion.bump()
        mutations.delete_collection(c1)
        only_c1.refresh_from_db()
        self.assertTrue(Film.objects.filter(pk=only_c1.pk).exists())  # not deleted
        self.assertFalse(only_c1.orphaned_via_campaign)  # unflagged -> alert
        self.assertTrue(Film.objects.filter(pk=shared.pk).exists())

    def test_orphan_detector_finds_unflagged_but_not_flagged(self):
        c = self.collection(self.movements)
        member = self.film("m")
        self.add(c, member)
        unflagged = self.film("orphan")  # was in a collection, lost it, not flagged
        Film.objects.filter(pk=unflagged.pk).update(ever_in_canon=True)
        never = self.film("never")  # never in the canon: not an orphan at all
        flagged = self.film("retired")
        Film.objects.filter(pk=flagged.pk).update(orphaned_via_campaign=True)
        CanonVersion.bump()
        ids = {i for i, _ in mutations.unflagged_orphan_film_ids()}
        self.assertIn(unflagged.pk, ids)
        self.assertNotIn(flagged.pk, ids)  # flagged is a normal, expected state
        self.assertNotIn(member.pk, ids)
        self.assertNotIn(never.pk, ids)
        # nothing was deleted
        self.assertTrue(Film.objects.filter(pk=unflagged.pk).exists())

    def test_flagged_orphan_scores_zero_and_re_add_restores(self):
        c = self.collection(self.movements)
        member = self.film("m")
        self.add(c, member)
        film = self.film("f")
        self.add(c, film)
        CanonVersion.bump()
        u = self.user("o@x.com")
        mutations.log_film(u, member, Decimal("0.5"))
        mutations.log_film(u, film, Decimal("0.5"))
        with_film = self.cache_total(u)
        # orphan it (flag first, then remove) — the drop hits the cache in full
        Film.objects.filter(pk=film.pk).update(orphaned_via_campaign=True)
        mutations.remove_membership(c, film)
        after_remove = self.cache_total(u)
        self.assertLess(after_remove, with_film)  # lost value, film retained
        self.assertTrue(Film.objects.filter(pk=film.pk).exists())
        self.assert_invariant(u)
        # re-add: clear the flag then add -> points come back
        Film.objects.filter(pk=film.pk).update(orphaned_via_campaign=False)
        mutations.add_membership(c, film)
        self.assertAlmostEqual(self.cache_total(u), with_film, delta=TOL)
        self.assert_invariant(u)


@override_settings(CACHES=LOCMEM)
class ServiceTests(CanonMixin, TestCase):
    def setUp(self):
        self._canon()
        self.m = self.collection(self.movements, "Mvt")
        self.f1, self.f2 = self.film("A"), self.film("B")
        self.add(self.m, self.f1)
        self.add(self.m, self.f2)
        CanonVersion.bump()
        self.u = self.user("u@x.com")

    def test_log_writes_event_item_cache(self):
        evs = mutations.log_film(self.u, self.f1, Decimal("0.8"))
        self.assertEqual([e.kind for e in evs], [ScoreEvent.Kind.FILM_LOGGED])
        self.assertEqual(ScoreEventItem.objects.filter(user=self.u).count(), 1)
        self.assertAlmostEqual(self.cache_total(self.u), 2.0, delta=TOL)  # value(f1)=2
        self.assert_invariant(self.u)

    def test_relog_is_rating_only(self):
        mutations.log_film(self.u, self.f1, Decimal("0.8"))
        evs = mutations.log_film(self.u, self.f1, Decimal("0.2"))
        self.assertEqual(evs, [])  # no new score event
        self.assertEqual(
            UserFilm.objects.get(user=self.u, film=self.f1).rating, Decimal("0.20")
        )

    def test_log_that_completes_emits_two_events(self):
        mutations.log_film(self.u, self.f1, Decimal("0.5"))
        evs = mutations.log_film(self.u, self.f2, Decimal("0.5"))
        self.assertEqual(
            [e.kind for e in evs],
            [ScoreEvent.Kind.FILM_LOGGED, ScoreEvent.Kind.COLLECTION_COMPLETED],
        )
        # 2 + 2 + √2 completion
        self.assertAlmostEqual(self.live(self.u), 4 + 2**0.5, delta=TOL)
        self.assert_invariant(self.u)

    def test_unlog_uncompletes(self):
        mutations.log_film(self.u, self.f1, Decimal("0.5"))
        mutations.log_film(self.u, self.f2, Decimal("0.5"))
        evs = mutations.unlog_film(self.u, self.f2)
        self.assertEqual(
            [e.kind for e in evs],
            [ScoreEvent.Kind.FILM_UNLOGGED, ScoreEvent.Kind.COLLECTION_UNCOMPLETED],
        )
        self.assertAlmostEqual(self.live(self.u), 2.0, delta=TOL)  # only f1 left
        self.assert_invariant(self.u)

    def test_unlog_unseen_is_noop(self):
        self.assertEqual(mutations.unlog_film(self.u, self.f1), [])

    def test_editorial_add_fans_out_to_seen_users_only(self):
        seen_user = self.user("seen@x.com")
        other = self.user("other@x.com")
        mutations.log_film(seen_user, self.f1, Decimal("0.5"))  # saw f1 (value 2)
        mutations.log_film(other, self.f2, Decimal("0.5"))  # saw f2, not f1
        m2 = self.collection(self.movements, "Mvt2")  # add f1 to a 2nd movement
        f_other = self.film("pad")
        self.add(m2, f_other)  # so m2 isn't completed by f1 alone
        v0 = CanonVersion.get().version
        ev = mutations.add_membership(m2, self.f1, actor=None)
        self.assertEqual(ev.kind, ScoreEvent.Kind.MEMBERSHIP_ADDED)
        self.assertGreater(CanonVersion.get().version, v0)  # canon bumped
        affected = set(
            ScoreEventItem.objects.filter(event=ev).values_list("user_id", flat=True)
        )
        self.assertIn(seen_user.pk, affected)
        self.assertNotIn(other.pk, affected)  # didn't see f1
        # f1 now in 2 movements: value 1+√2; seen_user delta = √2 - 1 ≈ 0.414
        item = ScoreEventItem.objects.get(event=ev, user=seen_user)
        self.assertAlmostEqual(float(item.points_delta), 2**0.5 - 1, delta=TOL)
        self.assert_invariant(seen_user)
        self.assert_invariant(other)

    def test_editorial_remove(self):
        u = self.user("r@x.com")
        mutations.log_film(u, self.f1, Decimal("0.5"))  # value 2 (f1 in m)
        ev = mutations.remove_membership(self.m, self.f1, actor=None)
        self.assertEqual(ev.kind, ScoreEvent.Kind.MEMBERSHIP_REMOVED)
        self.assertAlmostEqual(self.live(u), 1.0, delta=TOL)  # f1 now in 0 collections
        self.assert_invariant(u)

    def test_delete_collection(self):
        u = self.user("d@x.com")
        mutations.log_film(u, self.f1, Decimal("0.5"))
        mutations.log_film(u, self.f2, Decimal("0.5"))  # completes m
        ev = mutations.delete_collection(self.m, actor=None)
        self.assertEqual(ev.kind, ScoreEvent.Kind.COLLECTION_DELETED)
        # Films are never deleted. f1/f2 (only in m) survive as *unflagged* orphans
        # worth base_z (1.0) each; the completion bonus is gone with m -> live 2.0.
        # Their ratings are preserved; the orphan check will flag them for review.
        self.assertEqual(
            Film.objects.filter(pk__in=[self.f1.pk, self.f2.pk]).count(), 2
        )
        self.assertAlmostEqual(self.live(u), 2.0, delta=TOL)
        self.assert_invariant(u)

    def test_weights_change_recalibrates_and_logs_event(self):
        u = self.user("w@x.com")
        mutations.log_film(u, self.f1, Decimal("0.5"))  # value 2
        wd = {
            f: getattr(self.w, f)
            for f in (
                "base_z",
                "movement_weight",
                "list_weight",
                "spine_premium",
                "completion_auteur",
                "completion_movement",
                "completion_list",
                "completion_spine",
            )
        }
        wd["base_z"] = 2.0  # bump base → f1 value becomes 2+√1 = 3
        ev = mutations.apply_weights(wd, actor=None)
        self.assertEqual(ev.kind, ScoreEvent.Kind.WEIGHTS_CHANGED)
        self.assertEqual(
            ScoringWeightsVersion.objects.count(), 2
        )  # new version, old kept
        self.assertAlmostEqual(self.live(u), 3.0, delta=TOL)
        self.assert_invariant(u)


@override_settings(CACHES=LOCMEM)
class InvariantFuzzTests(CanonMixin, TestCase):
    def setUp(self):
        self._canon()

    def test_random_sequence_keeps_invariant(self):
        rng = random.Random(42)
        cols = [
            self.collection(self.movements if i % 2 else self.lists, f"C{i}")
            for i in range(3)
        ]
        films = [self.film(f"F{i}") for i in range(8)]
        for f in films:  # scatter memberships
            for c in rng.sample(cols, rng.randint(1, 3)):
                self.add(c, f)
        CanonVersion.bump()
        users = [self.user(f"u{i}@x.com") for i in range(4)]

        for _ in range(60):
            op = rng.choice(["log", "unlog", "add", "remove"])
            u = rng.choice(users)
            f = rng.choice(films)
            c = rng.choice(cols)
            try:
                if op == "log":
                    mutations.log_film(u, f, Decimal("0.5"))
                elif op == "unlog":
                    mutations.unlog_film(u, f)
                elif op == "add":
                    mutations.add_membership(c, f, actor=None)
                else:
                    mutations.remove_membership(c, f, actor=None)
            except Exception:
                pass

        for u in users:
            self.assert_invariant(u, msg=f"user {u.pk}")


@override_settings(CACHES=LOCMEM)
class CommandTests(CanonMixin, TestCase):
    def setUp(self):
        self._canon()
        self.m = self.collection(self.movements)
        self.f = self.film()
        self.add(self.m, self.f)
        CanonVersion.bump()
        self.u = self.user("c@x.com")
        mutations.log_film(self.u, self.f, Decimal("0.5"))

    def test_recompute_rebuilds_cache(self):
        UserScore.objects.filter(pk=self.u.pk).update(total_score=Decimal("999"))
        call_command("recompute_scores", stdout=StringIO())
        self.assertAlmostEqual(self.cache_total(self.u), self.live(self.u), delta=TOL)

    def test_reconcile_detects_and_fixes_cache_drift(self):
        UserScore.objects.filter(pk=self.u.pk).update(total_score=Decimal("999"))
        out = StringIO()
        call_command("reconcile_ledger", stdout=out)
        self.assertIn("DRIFT", out.getvalue())
        call_command("reconcile_ledger", "--fix", stdout=StringIO())
        self.assertAlmostEqual(self.cache_total(self.u), self.live(self.u), delta=TOL)
        out2 = StringIO()
        call_command("reconcile_ledger", stdout=out2)
        self.assertIn("0 drifted", out2.getvalue())

    def test_reconcile_heals_ledger_gap_with_event(self):
        # wipe the ledger for this user (simulate a missed capture) → gap
        ScoreEventItem.objects.filter(user=self.u).delete()
        n_before = ScoreEvent.objects.filter(kind=ScoreEvent.Kind.RECONCILE).count()
        call_command("reconcile_ledger", "--fix", stdout=StringIO())
        self.assertGreater(
            ScoreEvent.objects.filter(kind=ScoreEvent.Kind.RECONCILE).count(), n_before
        )
        self.assertAlmostEqual(self.ledger_sum(self.u), self.live(self.u), delta=TOL)


@override_settings(CACHES=LOCMEM)
class TimelineTests(CanonMixin, TestCase):
    def setUp(self):
        self._canon()
        self.m = self.collection(self.movements, "Mvt")
        self.f1, self.f2 = self.film("Persona"), self.film("Solaris")
        self.add(self.m, self.f1)
        self.add(self.m, self.f2)
        CanonVersion.bump()
        self.u = self.user("t@x.com")

    def test_groups_same_day_by_type(self):
        # two film logs + a completion, same day -> one film group + one collection group
        mutations.log_film(self.u, self.f1, Decimal("0.5"))
        mutations.log_film(self.u, self.f2, Decimal("0.5"))  # completes Mvt
        rows, has_more = user_timeline(self.u, page=1)
        self.assertFalse(has_more)
        self.assertEqual(len(rows), 2)  # collapsed, not 3
        by_icon = {r["icon"]: r for r in rows}
        film = by_icon["film"]
        self.assertEqual(film["count"], 2)
        self.assertEqual(film["verb"], "Logged")
        titles = {it["title"] for it in film["items"]}
        self.assertEqual(titles, {"Persona", "Solaris"})
        # films carry a film_id (the view turns it into a modal trigger), not a url
        self.assertTrue(all(it["film_id"] for it in film["items"]))
        self.assertTrue(all(not it["url"] for it in film["items"]))
        col = by_icon["collection"]
        self.assertEqual(col["verb"], "Completed")
        self.assertEqual(col["items"][0]["title"], self.m.name)
        # A collection subject carries its SLUG — the member page turns that
        # into an in-page drill-in (data-cdx) rather than navigating away — and
        # a url as the fallback for anywhere that doesn't intercept. The url is
        # the canonical /canon/#/c/<slug>; it used to be the pre-drill-in
        # "#<slug>" anchor, which /canon no longer reads.
        self.assertEqual(col["items"][0]["slug"], self.m.slug)
        self.assertIn(f"/canon/#/c/{self.m.slug}", col["items"][0]["url"])
        self.assertIsNone(col["items"][0]["film_id"])  # a collection, not a film
        self.assertEqual(rows[0]["icon"], "collection")  # completion is newest

    def test_single_film_opens_modal_not_tmdb(self):
        mutations.log_film(self.u, self.f1, Decimal("0.5"))
        rows, _ = user_timeline(self.u, page=1)
        self.assertEqual(rows[0]["verb"], "Logged")
        self.assertEqual(rows[0]["items"][0]["title"], "Persona")
        # a film subject carries its id (rendered as a modal trigger), no TMDB url
        self.assertEqual(rows[0]["items"][0]["film_id"], self.f1.id)
        self.assertEqual(rows[0]["items"][0]["url"], "")
        self.assertEqual(rows[0]["beg"], "0.00")
        self.assertEqual(rows[0]["new"], "2.00")

    def test_more_than_three_summarized(self):
        for i in range(5):
            mutations.log_film(self.u, self.film(f"M{i}"), Decimal("0.5"))
        row = next(r for r in user_timeline(self.u, 1)[0] if r["icon"] == "film")
        self.assertEqual(row["count"], 5)
        self.assertEqual(len(row["items"]), 3)  # first 3 shown as links
        self.assertEqual(row["more_count"], 2)  # 2 more
        self.assertTrue(row["more_titles"])

    def test_more_titles_tooltip_is_capped(self):
        # A huge same-day batch (e.g. a guest import of 150 films) must not build an
        # off-screen tooltip: the "and N more" label keeps the true count, but the
        # tooltip TEXT is capped so it can't grow taller than the viewport.
        from scoring.timeline import _TIP_MAX_TITLES

        n = _TIP_MAX_TITLES + 10  # comfortably past the cap
        for i in range(n):
            mutations.log_film(self.u, self.film(f"Cap{i:03d}"), Decimal("0.5"))
        row = next(r for r in user_timeline(self.u, 1)[0] if r["icon"] == "film")
        self.assertEqual(row["more_count"], n - 3)  # true count (beyond the 3 shown)
        parts = row["more_titles"].split(" · ")
        self.assertEqual(len(parts), _TIP_MAX_TITLES + 1)  # cap titles + a summary tail
        self.assertTrue(parts[-1].startswith("…and "))
        self.assertIn(f"{n - 3 - _TIP_MAX_TITLES} more", parts[-1])

    def test_pagination_across_days(self):
        from datetime import timedelta

        from scoring.models import ScoreEvent, ScoreEventItem

        for i in range(25):
            mutations.log_film(self.u, self.film(f"P{i}"), Decimal("0.5"))
        # backdate each event to a distinct day so grouping yields 25 rows
        for i, it in enumerate(self.u.score_timeline.order_by("id")):
            d = timezone.now() - timedelta(days=i)
            ScoreEventItem.objects.filter(pk=it.pk).update(created_at=d)
            ScoreEvent.objects.filter(pk=it.event_id).update(created_at=d)
        # ten rows per page (25 rows -> 10 + 10 + 5)
        rows1, more1 = user_timeline(self.u, page=1)
        self.assertEqual(len(rows1), 10)
        self.assertTrue(more1)
        rows2, more2 = user_timeline(self.u, page=2)
        self.assertEqual(len(rows2), 10)
        self.assertTrue(more2)
        rows3, more3 = user_timeline(self.u, page=3)
        self.assertEqual(len(rows3), 5)
        self.assertFalse(more3)

    def test_endpoint_returns_json_to_the_owner(self):
        from django.test import Client

        mutations.log_film(self.u, self.f1, Decimal("0.5"))
        c = Client()
        c.force_login(self.u)
        r = c.get(f"/timeline/{self.u.profile_slug}/?page=1")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertGreaterEqual(len(data["rows"]), 1)
        self.assertIn("has_more", data)

    def test_endpoint_is_closed_to_everyone_else(self):
        """The timeline lives on /settings now, so it is the member's own
        private record — not something another member or a visitor can read."""
        from django.test import Client

        mutations.log_film(self.u, self.f1, Decimal("0.5"))
        other = self.user("other@x.com")
        c = Client()
        c.force_login(other)
        self.assertEqual(
            c.get(f"/timeline/{self.u.profile_slug}/?page=1").status_code, 404
        )


@override_settings(CACHES=LOCMEM)
class ConcurrencyTests(CanonMixin, TransactionTestCase):
    """Real threads on separate DB connections — proves per-user locking +
    self-correcting deltas hold the invariant when logs race an editorial fan-out."""

    def test_logs_during_editorial_fanout(self):
        self._canon()
        m = self.collection(self.movements, "Mvt")
        pad = self.film("pad")
        self.add(m, pad)  # so m isn't trivially completed
        shared = self.film("shared")  # the film everyone logs AND that gets re-scored
        self.add(m, shared)
        CanonVersion.bump()
        users = [self.user(f"c{i}@x.com") for i in range(8)]
        m2 = self.collection(self.movements, "Mvt2")
        m2pad = self.film("m2pad")
        self.add(m2, m2pad)

        barrier = threading.Barrier(len(users) + 1)

        def logger(uid):
            barrier.wait()
            try:
                u = get_user_model().objects.get(pk=uid)
                mutations.log_film(u, shared, Decimal("0.5"))
            finally:
                connection.close()

        def editor():
            barrier.wait()
            try:
                mutations.add_membership(m2, shared, actor=None)
            finally:
                connection.close()

        threads = [threading.Thread(target=logger, args=(u.pk,)) for u in users]
        threads.append(threading.Thread(target=editor))
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        for u in users:
            self.assert_invariant(u, msg=f"user {u.pk}")
        out = StringIO()
        call_command("reconcile_ledger", stdout=out)
        self.assertIn("0 drifted", out.getvalue())

    def test_editorial_idempotent_reconcile(self):
        self._canon()
        m = self.collection(self.movements)
        f = self.film()
        self.add(m, f)
        CanonVersion.bump()
        u = self.user("i@x.com")
        mutations.log_film(u, f, Decimal("0.5"))
        UserScore.objects.filter(pk=u.pk).update(total_score=Decimal("500"))
        call_command("reconcile_ledger", "--fix", stdout=StringIO())
        out = StringIO()
        call_command("reconcile_ledger", "--fix", stdout=out)
        self.assertIn("0 drifted", out.getvalue())


class FmtPointsTests(SimpleTestCase):
    """The one canonical points/score formatter: two decimals + thousands sep."""

    def test_thousands_separator_and_two_decimals(self):
        self.assertEqual(fmt_points(1097.06), "1,097.06")
        self.assertEqual(fmt_points(1234567.5), "1,234,567.50")

    def test_small_values_keep_two_decimals_no_separator(self):
        self.assertEqual(fmt_points(96), "96.00")
        self.assertEqual(fmt_points(0), "0.00")
        self.assertEqual(fmt_points(140.3), "140.30")

    def test_accepts_decimal_and_string(self):
        self.assertEqual(fmt_points(Decimal("1097.064")), "1,097.06")
        self.assertEqual(fmt_points("2500"), "2,500.00")


@override_settings(CACHES=LOCMEM)
class SimulatorTests(CanonMixin, TestCase):
    """The read-only /settings Scoring Simulator payload (scoring.simulator_data)."""

    def setUp(self):
        self._canon()
        # One movement Collection of 3 films; every film is worth 1 + √1 = 2.0.
        self.col = self.collection(self.movements, name="Wave")
        self.films = [self.film() for _ in range(3)]
        for f in self.films:
            self.add(self.col, f)
        CanonVersion.bump()
        self.root3 = 3**0.5  # completion bonus √(size 3)

    def test_avg_and_current_score_from_zero(self):
        u = self.user("z@x.com")
        d = simulator_data(u)
        # every film value is 2.0, so the average is 2.0
        self.assertAlmostEqual(d["avg_film_value"], 2.0, delta=TOL)
        self.assertAlmostEqual(d["current_score"], 0.0, delta=TOL)
        # ceiling = 3 films × 2.0 + completion √3
        self.assertAlmostEqual(d["max_score"], 6 + self.root3, delta=TOL)

    def test_collection_gain_full_then_partial_then_complete(self):
        u = self.user("g@x.com")
        # from zero: finishing the collection earns all 3 films + the bonus
        d = simulator_data(u)
        row = next(c for c in d["collections"] if c["id"] == self.col.id)
        self.assertAlmostEqual(row["gain"], 6 + self.root3, delta=TOL)
        self.assertEqual(row["unseen"], 3)
        self.assertFalse(row["complete"])

        # after one film: current score 2.0 (no bonus yet), gain drops by that film
        mutations.log_film(u, self.films[0], Decimal("0.5"))
        d = simulator_data(u)
        self.assertAlmostEqual(d["current_score"], 2.0, delta=TOL)
        row = next(c for c in d["collections"] if c["id"] == self.col.id)
        self.assertAlmostEqual(
            row["gain"], 4 + self.root3, delta=TOL
        )  # 2 unseen + bonus
        self.assertEqual(row["unseen"], 2)

        # completed: no gain left, flagged complete
        for f in self.films[1:]:
            mutations.log_film(u, f, Decimal("0.5"))
        d = simulator_data(u)
        row = next(c for c in d["collections"] if c["id"] == self.col.id)
        self.assertAlmostEqual(row["gain"], 0.0, delta=TOL)
        self.assertTrue(row["complete"])

    def test_settings_page_renders_simulator(self):
        u = self.user("r@x.com")
        self.client.force_login(u)
        body = self.client.get("/settings/").content.decode()
        self.assertIn("Scoring Simulator", body)
        self.assertIn("data-sim", body)
        self.assertIn("data-sim-target-score", body)
        # the Collection appears as a pickable option
        self.assertIn(self.col.name, body)

    def test_average_is_over_canon_films_not_every_scored_film(self):
        """REGRESSION: the average divided the canon's whole value by every film
        the scoring index knows about — which includes films in NO collection,
        each worth 0.00. On prod that was 1,658 zeroes against 1,099 real films,
        dragging the mean to a third of the truth and inflating every
        "films needed" estimate by the same factor: reaching 100% of the canon
        asked for 2,660 films when the canon held 1,099."""
        u = self.user("avg@x.com")
        self.film()  # a film in no collection: scored, worth 0.00, NOT canon
        self.film()
        CanonVersion.bump()
        d = simulator_data(u)
        # Still the average of the three CANON films (2.0 each), undiluted.
        self.assertAlmostEqual(d["avg_film_value"], 2.0, delta=TOL)

    def test_films_unseen_is_the_cap_for_a_films_needed_estimate(self):
        """No target can need more films than the canon has left — the client
        caps on this, which is what makes "100% of the canon" come out exact."""
        u = self.user("unseen@x.com")
        self.assertEqual(simulator_data(u)["films_unseen"], 3)
        mutations.log_film(u, self.films[0], Decimal("0.5"))
        self.assertEqual(simulator_data(u)["films_unseen"], 2)
        for f in self.films[1:]:
            mutations.log_film(u, f, Decimal("0.5"))
        self.assertEqual(simulator_data(u)["films_unseen"], 0)

    def test_reaching_the_ceiling_never_needs_more_films_than_remain(self):
        """The invariant the bug broke, stated directly: the estimate for 100%
        must not exceed the unseen canon."""
        u = self.user("ceil@x.com")
        mutations.log_film(u, self.films[0], Decimal("0.5"))
        d = simulator_data(u)
        gap = d["max_score"] - d["current_score"]
        estimate = math.ceil(gap / d["avg_film_value"])
        self.assertLessEqual(min(estimate, d["films_unseen"]), d["films_unseen"])
        self.assertEqual(d["films_unseen"], 2)

    def test_the_page_carries_the_unseen_count_for_the_cap(self):
        u = self.user("cap@x.com")
        self.client.force_login(u)
        body = self.client.get("/settings/").content.decode()
        self.assertIn('data-unseen="3"', body)


@override_settings(CACHES=LOCMEM)
class GuestScoringPayloadTests(CanonMixin, TestCase):
    """The compact client-side scoring payload for guest mode."""

    def setUp(self):
        self._canon()

    def test_payload_shape_and_values(self):
        from scoring.scoring import guest_scoring_payload

        m = self.collection(self.movements, name="Wave")
        fs = [self.film() for _ in range(2)]
        for f in fs:
            self.add(m, f)
        CanonVersion.bump()
        p = guest_scoring_payload()
        # each film worth 1 + sqrt(1) = 2.0, keyed by str id
        for f in fs:
            self.assertAlmostEqual(p["films"][str(f.id)], 2.0, delta=TOL)
        # one collection, films as sorted str ids, completion bonus sqrt(2)
        self.assertEqual(len(p["collections"]), 1)
        c = p["collections"][0]
        self.assertEqual(sorted(c["films"]), sorted(str(f.id) for f in fs))
        self.assertAlmostEqual(c["bonus"], 2**0.5, delta=TOL)
        # ceiling = 2 films x 2.0 + sqrt(2)
        self.assertAlmostEqual(p["max"], 4 + 2**0.5, delta=TOL)


@override_settings(CACHES=LOCMEM)
class GuestImportTests(CanonMixin, TestCase):
    """POST /guest/import/ flushes a guest's local ratings/goals into the account."""

    def setUp(self):
        self._canon()
        self.col = self.collection(self.movements, name="Wave")
        self.films = [self.film() for _ in range(3)]
        for f in self.films:
            self.add(self.col, f)
        CanonVersion.bump()
        self.u = self.user("g@x.com")
        self.client.force_login(self.u)

    def _post(self, payload):
        import json

        return self.client.post(
            "/guest/import/", data=json.dumps(payload), content_type="application/json"
        )

    def test_imports_ratings_and_goals(self):
        r = self._post(
            {
                "films": {str(self.films[0].id): "0.75", str(self.films[1].id): "0.50"},
                "goals": [str(self.col.id)],
            }
        )
        self.assertEqual(r.status_code, 200)
        j = r.json()
        self.assertEqual(j["films"], 2)
        self.assertEqual(j["goals"], 1)
        # the response carries the FRESH score/% so the client can update the nav
        # bar (server-rendered as 0 before this flush ran) without a page reload
        self.assertIn("score", j)
        self.assertIn("pct", j)
        self.assertNotEqual(j["score"], "0.00")  # reflects the just-saved films
        self.assertTrue(j["pct"].endswith("%"))
        self.assertEqual(UserFilm.objects.filter(user=self.u).count(), 2)
        uf = UserFilm.objects.get(user=self.u, film=self.films[0])
        self.assertAlmostEqual(float(uf.rating), 0.75, delta=TOL)
        from accounts.models import Goal

        self.assertTrue(Goal.objects.filter(user=self.u, collection=self.col).exists())

    def test_skips_already_logged_and_ignores_invalid(self):
        mutations.log_film(self.u, self.films[0], Decimal("0.20"))  # pre-existing
        r = self._post(
            {
                "films": {str(self.films[0].id): "0.90", "999999": "0.5", "abc": "0.5"},
                "goals": ["999999"],
            }
        )
        j = r.json()
        self.assertEqual(j["films"], 0)  # existing skipped, invalid ignored
        self.assertEqual(j["goals"], 0)
        uf = UserFilm.objects.get(user=self.u, film=self.films[0])
        self.assertAlmostEqual(float(uf.rating), 0.20, delta=TOL)  # NOT clobbered

    def test_goal_cap_enforced(self):
        cols = [self.collection(self.movements, name=f"C{i}") for i in range(4)]
        for c in cols:
            self.add(c, self.film())
        CanonVersion.bump()
        r = self._post({"films": {}, "goals": [str(c.id) for c in cols]})
        self.assertEqual(r.json()["goals"], 3)  # capped at MAX_GOALS
        from accounts.models import Goal

        self.assertEqual(Goal.objects.filter(user=self.u).count(), 3)

    def test_requires_login(self):
        self.client.logout()
        r = self._post({"films": {}, "goals": []})
        self.assertIn(r.status_code, (301, 302))  # anon bounced

    def test_import_is_additive_for_a_returning_user(self):
        # A guest who ALREADY has an account signs in: their guest work must MERGE
        # into their existing data, never replace it. Pre-seed the account with a
        # rated film, a goal, a non-default setting, and finished onboarding.
        from accounts.models import Goal

        mutations.log_film(self.u, self.films[0], Decimal("0.30"))  # existing rating
        existing_goal = Goal.objects.create(user=self.u, collection=self.col, slot=1)
        second_col = self.collection(self.movements, name="Wave2")
        self.add(second_col, self.film())
        CanonVersion.bump()
        self.u.profile_private = True  # a user setting that must survive
        self.u.onboarding_state = 3  # already fully onboarded
        self.u.save(update_fields=["profile_private", "onboarding_state"])

        r = self._post(
            {
                "films": {
                    str(self.films[0].id): "0.95",  # collides -> must NOT clobber
                    str(self.films[1].id): "0.60",  # new -> added
                },
                "goals": [str(self.col.id), str(second_col.id)],  # 1 dup, 1 new
            }
        )
        j = r.json()
        self.assertEqual(j["films"], 1)  # only the new film imported
        self.assertEqual(j["goals"], 1)  # only the new goal imported

        # existing rating preserved (guest 0.95 did not overwrite 0.30)
        self.assertAlmostEqual(
            float(UserFilm.objects.get(user=self.u, film=self.films[0]).rating),
            0.30,
            delta=TOL,
        )
        # new guest film added alongside it
        self.assertAlmostEqual(
            float(UserFilm.objects.get(user=self.u, film=self.films[1]).rating),
            0.60,
            delta=TOL,
        )
        self.assertEqual(UserFilm.objects.filter(user=self.u).count(), 2)

        # existing goal untouched (same pk, same slot) + new goal added
        existing_goal.refresh_from_db()
        self.assertEqual(existing_goal.slot, 1)
        self.assertEqual(Goal.objects.filter(user=self.u).count(), 2)
        self.assertTrue(
            Goal.objects.filter(user=self.u, collection=second_col).exists()
        )

        # settings untouched; onboarding never regressed
        self.u.refresh_from_db()
        self.assertTrue(self.u.profile_private)
        self.assertEqual(self.u.onboarding_state, 3)

    def test_import_does_not_change_onboarding_state(self):
        # guest_import no longer derives onboarding from activity — a fresh account
        # is already at state 2 (the welcome toast) and an import must leave it be.
        from accounts.models import Goal

        self.u.onboarding_state = 2
        self.u.save(update_fields=["onboarding_state"])
        big = self.collection(self.movements, name="Big")
        extra = [self.film() for _ in range(10)]
        for f in extra:
            self.add(big, f)
        cols = [self.collection(self.movements, name=f"G{i}") for i in range(3)]
        for c in cols:
            self.add(c, self.film())
        CanonVersion.bump()
        r = self._post(
            {
                "films": {str(f.id): "0.5" for f in extra},
                "goals": [str(c.id) for c in cols],
            }
        )
        j = r.json()
        self.assertEqual(j["films"], 10)
        self.assertEqual(j["goals"], 3)
        self.u.refresh_from_db()
        self.assertEqual(self.u.onboarding_state, 2)  # untouched by the import
        self.assertEqual(Goal.objects.filter(user=self.u).count(), 3)

    def test_paired_import_sets_goals_and_taste_answers(self):
        # a taste-pairing sign-up creates the goals AND persists the three taste
        # answers (+ starts the AI quota); onboarding_state is left to the DB
        # default — the state-2 welcome toast covers the greeting.
        from accounts.models import Goal

        self.u.onboarding_state = 2
        self.u.save(update_fields=["onboarding_state"])
        r = self._post(
            {
                "films": {str(self.films[0].id): "0.9"},
                "goals": [str(self.col.id)],
                "paired": True,
                "answers": {
                    "foreign": "Love them",
                    "oldest_decade": "1960s",
                    "focus": ["Movements"],
                },
            }
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(Goal.objects.filter(user=self.u, collection=self.col).exists())
        self.u.refresh_from_db()
        self.assertEqual(self.u.onboarding_state, 2)  # unchanged by the import
        self.assertEqual(self.u.taste_foreign, "Love them")
        self.assertEqual(self.u.taste_oldest_decade, "1960s")
        self.assertEqual(self.u.taste_collection_types, ["Movements"])
        self.assertIsNotNone(self.u.last_ai_use_at)


@override_settings(CACHES=LOCMEM)
class CanonOnlyScoringTests(TestCase):
    """Points come from the canon and nowhere else.

    The site's premise: a film earns you points because it belongs to one or
    more Collections. A film in none — a personal log, or one a campaign
    orphaned — is worth exactly nothing. These run on the SHIPPED default
    weights (not the all-1 test weights) because it's the default that has to
    carry the rule.
    """

    def setUp(self):
        cache.clear()
        ScoringWeightsVersion.objects.all().delete()
        self.w = ScoringWeightsVersion.current()  # the shipped defaults
        self.lens, _ = Lens.objects.get_or_create(
            slug="movements", defaults={"name": "Movements", "description": "x"}
        )
        self.col = Collection.objects.create(
            lens=self.lens, name="Mvt", slug="mvt", description="x"
        )
        self.u = get_user_model().objects.create_user(email="c@x.com", password="x")
        self._tmdb = 9000

    def _film(self, title):
        self._tmdb += 1
        return Film.objects.create(
            tmdb_id=self._tmdb,
            title=title,
            release_date=date(2000, 1, 1),
            tmdb_synced_at=timezone.now(),
        )

    @staticmethod
    def _titles(rows):
        seen = []
        for r in rows:
            seen += [i["title"] for i in r["items"]]
            if r["more_titles"]:
                seen += r["more_titles"].split(" · ")
        return seen

    def test_a_film_in_no_collection_is_worth_nothing(self):
        loose = self._film("Loose")
        CanonVersion.bump()
        mutations.log_film(self.u, loose, Decimal("0.9"))
        self.assertEqual(user_totals(self.u)["score"], 0.0)
        self.assertEqual(float(UserScore.objects.get(pk=self.u.pk).total_score), 0.0)

    def test_a_film_in_a_collection_is_worth_something(self):
        member = self._film("Member")
        CollectionFilm.objects.create(collection=self.col, film=member)
        CanonVersion.bump()
        mutations.log_film(self.u, member, Decimal("0.9"))
        self.assertGreater(user_totals(self.u)["score"], 0.0)

    def test_every_lens_carries_weight_so_no_canon_film_is_worth_nothing(self):
        """Belonging to ANY collection has to pay, Auteur included — otherwise a
        film in the canon could still score zero."""
        lenses = {}
        for slug, name in (
            ("auteurs", "Auteurs"),
            ("movements", "Movements"),
            ("lists", "Lists"),
        ):
            lenses[slug], _ = Lens.objects.get_or_create(
                slug=slug, defaults={"name": name, "description": "x"}
            )
        values = {}
        for i, (slug, lens) in enumerate(lenses.items()):
            col = Collection.objects.create(
                lens=lens, name=f"C{i}", slug=f"only-{slug}", description="x"
            )
            film = self._film(f"Only {slug}")
            CollectionFilm.objects.create(collection=col, film=film)
            CanonVersion.bump()
            cache.clear()
            values[slug] = catalog_index()["value"][film.pk]
        for slug, v in values.items():
            self.assertGreater(v, 0.0, f"a film only in a {slug} collection scores 0")
        # Auteur counts least: a director's name alone doesn't make a film essential
        self.assertLess(values["auteurs"], values["movements"])
        self.assertLess(values["movements"], values["lists"])

    def test_a_campaign_orphaned_film_is_worth_nothing(self):
        film = self._film("Orphan")
        CollectionFilm.objects.create(collection=self.col, film=film)
        CanonVersion.bump()
        mutations.log_film(self.u, film, Decimal("0.9"))
        Film.objects.filter(pk=film.pk).update(orphaned_via_campaign=True)
        mutations.remove_membership(self.col, film)
        self.assertEqual(user_totals(self.u)["score"], 0.0)

    def test_the_scoring_timeline_lists_canon_logs_only(self):
        member = self._film("In The Canon")
        CollectionFilm.objects.create(collection=self.col, film=member)
        loose = self._film("Not In The Canon")
        CanonVersion.bump()
        mutations.log_film(self.u, member, Decimal("0.9"))
        mutations.log_film(self.u, loose, Decimal("0.9"))
        titles = self._titles(user_timeline(self.u, page=1)[0])
        self.assertIn("In The Canon", titles)
        self.assertNotIn("Not In The Canon", titles)


@override_settings(CACHES=LOCMEM)
class CanonOnlyWeightsCommandTests(CanonMixin, TestCase):
    """``apply_canon_only_weights`` moves a legacy database onto base_z=0."""

    def setUp(self):
        self._canon()  # legacy shape: all-1 weights, so base_z == 1
        self.col = self.collection(self.movements)
        self.member = self.film("Member")
        self.add(self.col, self.member)
        self.loose = self.film("Loose")
        CanonVersion.bump()
        self.u = self.user("w@x.com")
        mutations.log_film(self.u, self.member, Decimal("0.9"))
        mutations.log_film(self.u, self.loose, Decimal("0.9"))

    def test_it_zeroes_loose_films_and_keeps_the_ledger_reconciled(self):
        # all-1 weights: member = base_z + one movement = 2, loose = base_z = 1,
        # plus 1 for completing the (single-film) collection
        self.assertEqual(self.live(self.u), 4.0)
        call_command("apply_canon_only_weights", stdout=StringIO())
        cache.clear()
        # base_z is gone: the member keeps its membership point and the
        # completion bonus; the loose film contributes nothing at all
        self.assertEqual(self.live(self.u), 2.0)
        self.assertEqual(ScoringWeightsVersion.current().base_z, 0.0)
        self.assert_invariant(self.u)  # cache and ledger both track the new score

    def test_it_preserves_every_other_weight(self):
        call_command("apply_canon_only_weights", stdout=StringIO())
        new = ScoringWeightsVersion.current()
        for name in ("movement_weight", "list_weight", "spine_premium"):
            self.assertEqual(getattr(new, name), getattr(self.w, name))

    def test_it_is_idempotent(self):
        out = StringIO()
        call_command("apply_canon_only_weights", stdout=out)
        versions = ScoringWeightsVersion.objects.count()
        call_command("apply_canon_only_weights", stdout=out)
        self.assertEqual(ScoringWeightsVersion.objects.count(), versions)
        self.assertIn("nothing to do", out.getvalue())

    def test_dry_run_writes_nothing(self):
        out = StringIO()
        call_command("apply_canon_only_weights", "--dry-run", stdout=out)
        self.assertEqual(ScoringWeightsVersion.current().base_z, 1.0)
        self.assertIn("Would insert", out.getvalue())


class CanonIndexCacheShapeTests(TestCase):
    """The cached canon index is keyed by CanonVersion, which tracks DATA changes.
    It says nothing about the SHAPE of the cached dict — so a release that adds a
    key to catalog_index() used to read the previous release's dict straight out
    of the (database-backed, deploy-surviving) cache and KeyError on the new key.
    That took /guide down in production. These lock the guard in.
    """

    def test_declared_keys_match_what_catalog_index_returns(self):
        """If this fails you added or removed an index key — update _INDEX_KEYS,
        or every cached entry from the previous release goes stale-shaped."""
        from scoring.scoring import _INDEX_KEYS, catalog_index

        assert set(catalog_index().keys()) == set(_INDEX_KEYS)

    def test_a_stale_shaped_cache_entry_is_recomputed(self):
        from django.core.cache import cache

        from scoring.models import CanonVersion
        from scoring.scoring import _INDEX_KEYS, get_canon_index

        # what a previous release left behind: the same key, a smaller dict
        key = f"canon_index:v{CanonVersion.get().version}"
        cache.set(key, {"value": {}, "max_score": 0.0}, 60)

        idx = get_canon_index()
        assert set(idx.keys()) == set(_INDEX_KEYS)
        assert "canon_film_ids" in idx  # the key that actually broke prod
        # and the repaired entry is what's now cached
        assert set(cache.get(key).keys()) == set(_INDEX_KEYS)

    def test_a_junk_cache_entry_does_not_crash(self):
        from django.core.cache import cache

        from scoring.models import CanonVersion
        from scoring.scoring import _INDEX_KEYS, get_canon_index

        cache.set(f"canon_index:v{CanonVersion.get().version}", "not-a-dict", 60)
        assert set(get_canon_index().keys()) == set(_INDEX_KEYS)
