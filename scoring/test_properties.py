"""Property-based scoring invariants (Hypothesis).

Where ``scoring/tests.py`` pins specific numbers and ``InvariantFuzzTests`` fuzzes
the *stateful* write path (log/unlog/editorial → cache == live == ledger), these
formalize the *mathematical laws* of the score itself over arbitrary seen-sets:

  * the score stays within ``[0, max_score]`` for any subset;
  * seeing more never lowers it, and each newly-seen film adds at least its own
    value (completion bonuses only add on top);
  * seeing nothing scores 0; seeing everything hits the ceiling exactly;
  * completing a collection's films grants that collection's bonus.

These drive the pure reader ``user_totals(idx, seen)``, so an example only picks a
seen-set and reads — **no per-example database writes** — which is what lets them
run under Hypothesis without transaction friction. Because ``catalog_index()``
scans *every* film in the database, the canon must be the only data present: a
``TransactionTestCase`` flushes to a clean slate before each test, so films from
a preceding test class can't leak into the index (a plain ``TestCase`` doesn't
guarantee that isolation once Hypothesis's per-example transactions are in play).
"""

from math import sqrt

from django.core.cache import cache
from django.test import override_settings
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from hypothesis.extra.django import TransactionTestCase

from scoring.models import CanonVersion
from scoring.scoring import _completion_weight, catalog_index, user_totals
from scoring.tests import LOCMEM, TOL, CanonMixin

N_FILMS = 6

# DB reads only, so the default deadline is generous; bump examples for a
# thorough sweep of the subset lattice. differing_executors is suppressed because
# the mutation runner (mutmut) invokes each test from separate executors — these
# pure, deterministic reads don't rely on cross-executor example replay.
PROP = settings(
    deadline=None,
    max_examples=75,
    suppress_health_check=[HealthCheck.differing_executors],
)

film_index = st.integers(min_value=0, max_value=N_FILMS - 1)
subset_mask = st.integers(min_value=0, max_value=2**N_FILMS - 1)


@override_settings(CACHES=LOCMEM)
class ScorePropertyTests(CanonMixin, TransactionTestCase):
    def setUp(self):
        self._canon()
        # A fixed canon: 6 films scattered across 2 movements, a themed list, and
        # the spine — enough shape that values and completion bonuses both vary.
        self.mov1 = self.collection(self.movements, "M1")
        self.mov2 = self.collection(self.movements, "M2")
        self.lst = self.collection(self.lists, "L1")
        self.spine = self.collection(self.lists, "S", is_spine=True)
        self.collections = [self.mov1, self.mov2, self.lst, self.spine]
        self.films = [self.film(f"F{i}") for i in range(N_FILMS)]
        memberships = {
            0: [self.mov1],
            1: [self.mov1, self.mov2],
            2: [self.lst],
            3: [self.spine],
            4: [self.mov1, self.lst, self.spine],
            5: [self.mov2],
        }
        for i, cols in memberships.items():
            for col in cols:
                self.add(col, self.films[i])
        CanonVersion.bump()
        cache.clear()
        # One fresh, uncached index over the fixed canon; every example reads it.
        self.idx = catalog_index()

    def seen_of(self, mask):
        return {self.films[i].id for i in range(N_FILMS) if mask & (1 << i)}

    def score(self, seen):
        return user_totals(None, self.idx, seen)

    @PROP
    @given(mask=subset_mask)
    def test_score_is_bounded_and_counts_are_consistent(self, mask):
        seen = self.seen_of(mask)
        t = self.score(seen)
        self.assertGreaterEqual(t["score"], -TOL)
        self.assertLessEqual(t["score"], t["max_score"] + TOL)
        self.assertEqual(t["seen_count"], len(seen & self.idx["film_ids"]))
        self.assertEqual(t["not_seen"], t["film_count"] - t["seen_count"])

    @PROP
    @given(mask=subset_mask, extra=film_index)
    def test_seeing_a_film_never_lowers_and_adds_its_value(self, mask, extra):
        base = self.seen_of(mask)
        x = self.films[extra].id
        s0 = self.score(base)["score"]
        s1 = self.score(base | {x})["score"]
        self.assertGreaterEqual(s1 + TOL, s0)  # monotone
        if x not in base:
            # the film's own value lands in full; any completion bonus adds more
            self.assertGreaterEqual(s1 + TOL, s0 + self.idx["value"][x])

    @PROP
    @given(a=subset_mask, b=subset_mask)
    def test_score_is_monotone_under_subset(self, a, b):
        sub, sup = self.seen_of(a & b), self.seen_of(a | b)  # sub ⊆ sup
        self.assertGreaterEqual(
            self.score(sup)["score"] + TOL, self.score(sub)["score"]
        )

    def test_seeing_nothing_scores_zero(self):
        t = self.score(set())
        self.assertAlmostEqual(t["score"], 0.0, delta=TOL)
        self.assertEqual(t["collections_completed"], 0)
        self.assertEqual(t["pct"], 0)

    def test_seeing_everything_hits_the_ceiling(self):
        t = self.score(set(self.idx["film_ids"]))
        self.assertAlmostEqual(t["score"], t["max_score"], delta=TOL)
        self.assertEqual(t["pct"], 100)
        self.assertEqual(t["collections_completed"], len(self.collections))

    @PROP
    @given(which=st.integers(min_value=0, max_value=3))
    def test_completing_a_collection_grants_its_bonus(self, which):
        col = self.collections[which]
        films = self.idx["coll_films"][col.id]
        t = self.score(set(films))
        self.assertGreaterEqual(t["collections_completed"], 1)
        w = self.idx["weights"]
        bonus = _completion_weight(
            w, self.idx["coll_lens"][col.id], self.idx["coll_spine"][col.id]
        ) * sqrt(len(films))
        self.assertGreaterEqual(t["completion_points"] + TOL, bonus)
