# CineBrats Automated Test Suite — Design Plan

> Status: **design only** (not yet built). The "are these tests actually any
> good?" question is built into the core of this plan — see §5.

## 1. Objectives & principles

- **Risk-weighted, not uniform.** Effort follows blast radius. Scoring
  (state/ledger/cache, locking, money-like invariants) is the crown jewel and
  gets the deepest treatment; a demo/throwaway view gets a smoke test or nothing.
- **Test behavior, not implementation.** Assert on observable outcomes (scores,
  responses, DB state), not private call sequences — so tests survive refactors
  and only fail on real regressions.
- **Fast, deterministic, isolated.** No real network, frozen time, seeded
  randomness, per-test DB rollback. A flaky test is worse than no test.
- **The pyramid.** Many cheap unit tests, fewer integration/view tests, a thin
  cap of end-to-end. Keeps the suite fast as it grows (the "scalable" requirement).
- **Every bug becomes a test.** Regression-first is a rule, not a suggestion (§5).

## 2. Current state (baseline)

~37 tests: access-control (accounts), hero banners (catalog), Guide CRUD
(siteadmin), and a strong scoring set (engine, cache, invariant fuzz,
concurrency, timeline, commands). Good bones — scoring already models invariants
and concurrency, which is the right instinct. Gaps: no coverage/mutation
measurement, no factories (fixture boilerplate will fight scale), external TMDB
paths untested, editorial/content rendering thin, no CI gating, and no way today
to answer "do these tests catch bugs?"

## 3. Test architecture — layers mapped to CineBrats

- **L1 — Pure unit (no DB).** Scoring formula math, timeline grouping/verb logic,
  slug/handle/URL validators, markdown filter, `_hero_candidates`, token
  substitution. Fastest, most numerous.
- **L2 — Model & DB.** Constraints (unique collection/film membership), cascades,
  signals (UserFilm/CollectionFilm → score recompute), and the **UTC guardrail**
  (saving a naive datetime must raise). ImageField/HeroImage behavior.
- **L3 — Service layer (scoring/mutations).** log/unlog → cache row correctness;
  completion bonuses "just appear"; **recompute + reconcile idempotency** (run
  twice = same result); ledger sum == cache == live-computed; the reader/writer
  canon lock ordering. Concurrency tests prove no deadlock / no lost update.
- **L4 — Views/integration (Django test client).** The **access-control matrix** —
  parametrized `(anon, member, staff) × (public, member-only, staff-only)` routes
  as one data-driven test. Form CRUD (Guide, banners, settings, profile), JSON
  endpoints (favorites, log/unlog, goals), redirects, message/toast flashes.
- **L5 — Contract/boundary (external).** TMDB and allauth mocked at the HTTP
  boundary; a small set of **contract tests** pinning the expected response shape
  so an upstream change surfaces as a test failure, not a prod 500.
- **L6 — Property-based / invariants (Hypothesis).** Formalize scoring invariants
  over generated catalogs + watch-histories: *score never decreases when a
  Collection is added*, *score is order-independent*, *0 ≤ score ≤ max*, *unlog
  then relog is identity*. Where subtle scoring bugs hide.
- **L7 — Migration tests.** Migrations apply forward cleanly on an empty DB; the
  hand-written data migrations (FAQ edits, honorable-mention removal, icon seeds)
  transform data as claimed.
- **L8 — Smoke/E2E (thin).** Every key page renders 200 for the right role (home,
  canon, profile, guide, settings, admin). Optionally later: **Playwright** for
  the one thing unit tests can't touch — the homepage pitch modal's two-phase
  animation + sign-in buttons.

## 4. Tooling & infrastructure

| Concern | Tool | Why |
|---|---|---|
| Runner | pytest + pytest-django (already in, on 3.12) | Fixtures, params, markers |
| Test data | factory_boy + Faker (or model-bakery) | Kills fixture boilerplate; a `CanonFactory` builds scoring scenarios fast |
| Coverage | coverage.py (branch) via pytest-cov | A floor, not a goal (§5) |
| Invariants | Hypothesis | Property-based scoring tests |
| **Mutation** | `scripts/mutation_battery.py` (mutmut deferred) | The real "do tests catch bugs?" signal (§5). mutmut 3.x's sandbox-copy + stats plugin breaks pytest-django's transaction isolation on this Django + Hypothesis suite, so the battery injects the same mutant shapes deterministically instead. |
| Determinism | time-machine (freeze time), pytest-randomly (order), pytest-socket (block network) | No flakiness, no hidden order-dependence |
| Speed/scale | pytest-xdist (parallel), markers (`unit`/`db`/`slow`) | Bound wall-time as the suite grows |
| HTTP boundary | responses / vcrpy | Deterministic TMDB tests |
| E2E (later) | Playwright | The JS modal only |

Structure: shared `conftest.py` per app + a top-level one; factories in
`tests/factories.py`; tiered markers so `pytest -m unit` runs in seconds and the
full suite runs in CI.

## 5. ⭐ Validating the tests themselves (meaningful · scalable · bug-catching)

The suite that grades the suite.

- **A. Mutation testing = the primary quality signal.** Coverage tells you a line
  *ran*; mutation testing tells you a line is *asserted on*. mutmut injects faults
  (flip `>` to `>=`, drop a `+`, negate a condition) and reruns tests; a
  **surviving mutant** = a bug the suite would miss.
  - Metric: **mutation score** (% killed), tracked per module.
  - Targets by tier: **scoring ≥ 90%**, other service/model ≥ 75%, views ≥ 60%,
    throwaway/demo excluded.
  - Surviving mutants become a worklist of missing assertions. Run on `scoring/`
    first, then expand. (Nightly, not per-PR — it's slow.)
- **B. Coverage as a floor, explicitly not the goal.** Branch-coverage gate (e.g.
  85% overall, 95% scoring) so PRs can't *drop* coverage — paired with the warning
  that coverage is gameable and mutation score is the truth. Catches the classic
  failure: a test that executes code but **asserts nothing**.
- **C. No-assertion guard.** A lint/heuristic flagging test functions with no
  `assert`/`assertRaises`/`assertContains` — cheap defense against vacuous tests;
  mutation testing is the backstop.
- **D. Regression discipline (captures remediations).** Rule: **every bug fix opens
  with a test that fails on the buggy code, then goes green with the fix.** The red
  proof is evidence the test actually captures that bug. Track "tests added per bug."
- **E. The fire-drill / canary (empirical proof it catches real bugs).**
  Periodically (scheduled CI job, or a quarterly manual drill) **deliberately
  reintroduce a known past bug** — or revert a real fix — and confirm the suite goes
  red. If it stays green, that's a demonstrated gap. Turns "I think the tests are
  good" into "I proved they catch this class of bug."
- **F. Flakiness / determinism sweep.** Nightly job runs the suite under randomized
  order (pytest-randomly) and repeated N times; any nondeterministic failure is
  quarantined and fixed. A suite you can't trust is one people learn to ignore.
- **G. Scalability metrics.** Track wall-clock runtime and `--durations` per test
  over time with a budget (e.g. full suite < ~60s locally, parallelized).
  Slow-test creep is a design smell caught early.
- **H. Trend tracking.** Record coverage %, mutation score, flake count, runtime as
  CI artifacts over time (Qlty can surface some) — so test *quality* is monitored,
  not assumed once.

## 6. Metrics & acceptance criteria

"Robust" when, sustained over time: scoring mutation score ≥ 90% and overall
≥ ~75%; branch coverage above the gate with no regressions; **zero known flaky
tests**; full suite under the runtime budget; the fire-drill reliably goes red;
and the "test per bug" ratio stays ≥ 1.

## 7. CI / automation

- **Per PR (fast, blocking):** unit + db + view tiers, coverage gate, ruff/djLint
  (already wired via pre-commit; mirror in CI).
- **Nightly (slow, reported):** mutation run on scoring, full flakiness sweep, e2e,
  migration-apply check, `pip-audit` / `qlty check`.
- **On demand:** the fire-drill.

## 8. Rollout — phased

1. **Foundation** — pytest config, factories, coverage wired, network blocked, time
   frozen; port existing tests; establish the access-control matrix.
2. **Harden the crown jewel** — Hypothesis invariants + expand scoring
   service/concurrency tests; stand up **mutation testing on `scoring/`**; fix
   surviving mutants. **Done:** `scoring/test_properties.py` formalizes the score
   laws (bounds, monotonicity, subset-monotonicity, empty/full, completion bonus)
   as pure reads over `user_totals`; `scripts/mutation_battery.py` injects 9
   representative faults into `scoring.py`/`mutations.py` (9/9 killed). The battery
   surfaced a real gap — no test exercised a *spine* collection's completion bonus
   (the movement tests missed it, and the property assertion was tautological) —
   fixed by `EngineTests.test_spine_completion_uses_the_spine_bonus`. Accepted
   survivor: the canon SHARE→UPDATE lock swap has no correctness effect (only
   reduces concurrency), so the correctness suite rightly ignores it.
3. **Breadth** — views/CRUD/JSON endpoints, TMDB contract tests, migration tests;
   coverage gate + no-assert guard in CI. **Done:** `tests/test_endpoints.py`
   (log/unlog, goal toggle + cap, Top Ten favorites, person lookup, onboarding —
   contract, status, method/auth guards), `tests/test_tmdb_contract.py` (mocks
   `catalog.tmdb._get` to pin the TMDB payload shape; sync/basics/search/person +
   the no-release-date ingestion rule), `tests/test_admin_crud.py` (Lens
   create/edit/delete write paths + staff gating + PROTECT-blocked delete), and
   `tests/test_migrations.py` (seed-lenses, honorable-mention removal, profile-slug
   backfill via django-test-migrations). CI (`.github/workflows/ci.yml`) runs ruff,
   `makemigrations --check`, the no-assertion guard (`scripts/check_test_assertions
   .py`), and pytest with the branch-coverage gate (`fail_under = 55`); a nightly
   job runs the mutation battery. Overall coverage ~57% (scoring far higher).
4. **Meta & E2E** — nightly mutation/flakiness/fire-drill jobs, trend dashboards;
   optional Playwright for the modal. Regression discipline is live from Phase 1 on.

## 9. Anti-patterns to actively avoid

Over-mocking (tests that pass while prod breaks); brittle assertions on exact
HTML/whitespace (assert on structure/data instead); testing the framework
(Django's ORM works); coverage-chasing without assertions; unpinned
time/randomness/network; and slow, serialized suites people stop running.

## 10. Open decisions (before building)

1. **pytest-native vs Django `TestCase`** — move to pytest style + factories
   (cleaner, scales better), gradually rewriting the existing `self.assert*` tests?
   Or keep both?
2. **Mutation-testing depth** — scoring-only to start (recommended), or broader?
3. **E2E scope** — a Playwright harness for the homepage modal, or keep frontend as
   manual QA for now?
4. **The `ai/` pipeline** — test now against the current shape, or defer until the
   design settles?
