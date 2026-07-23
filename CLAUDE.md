# CineBrats — Project Instructions

## Time / timestamps

- **The database must ALWAYS persist all timestamps in UTC — strictly and without exception.**
- This is enforced by Django config: `USE_TZ = True` and `TIME_ZONE = 'UTC'` in `cinebrats/settings.py`. Never change these.
- All datetime columns must be timezone-aware (`DateTimeField` with `USE_TZ=True` → Postgres `timestamptz`). Never store naive datetimes.
- Always use `django.utils.timezone.now()` (UTC-aware), never `datetime.now()` (naive/local).
- Convert to a user's local time zone only at the **presentation layer**, never on write and never in the stored value.
- **Enforcement:** `cinebrats/settings.py` escalates Django's naive-datetime `RuntimeWarning` to a hard error (`warnings.filterwarnings("error", ...)`), so saving a naive datetime to a `DateTimeField` raises instead of silently coercing. Do not remove this filter.
- Note: Postgres `timestamptz` cannot itself reject naive input (it silently coerces using the session time zone), so enforcement lives at the Django/application boundary, which is where all writes go.

## Database

- Postgres only (dev and prod). DB: `cinebrats_db`, user `cinebrats_user`; credentials in gitignored `.env`.
- Never commit database files or dumps (`*.sqlite3`, `*.db`, `*.sql`, `*.dump`) or `.env`.

## Authentication

- Custom user model: `accounts.User` (thin `AbstractUser` subclass). `AUTH_USER_MODEL = 'accounts.User'`. Always reference via `settings.AUTH_USER_MODEL` / `get_user_model()`, never import the class directly.
- **Identify users by the surrogate integer primary key (`User.id`) everywhere.** Every user reference is a FK/OneToOne to `AUTH_USER_MODEL` (→ `id`) — never store, join on, or key by email. `email` is the login field (`USERNAME_FIELD`) and a human-readable display label only; it can change (it comes from the OAuth provider), so it must never be used as an identifier, FK target, dict/JSON key, URL segment, or stored reference. Using `email` as a *search field* (e.g. admin `search_fields`) or for authentication is fine — those aren't identity keys. Public profiles are addressed by the separate, unique `profile_slug`, not email.
- Auth is third-party only (Google/Apple) via `django-allauth` (added when the login/onboarding UI is built). No passwords, frictionless sign-up.
- **Do NOT build a `user_identities` table.** allauth's `SocialAccount` model IS that table (provider + provider-uid → user, plus token storage and multi-provider linking). We adopt it; we do not roll our own.
- The user model keeps the standard `AbstractUser` admin/permissions fields (`is_staff`, `groups`, `user_permissions`). These power `/admin` access and allauth compatibility — they are for site administration, not end-user features. Keep them.
- **TODO (when building the Google/Apple signup flow):** ensure new social users are created with `is_staff=False` and no special permissions by default (already the default behavior, so effectively free). `/admin` access stays limited to accounts explicitly elevated (e.g. the superuser).

## Goals (replaces the doc's `watchlist`)

- No `watchlist` table — Letterboxd's job, not CineBrats's. Instead, users set **Goals** at the Collection level ("become an expert in <Collection>" = commit to completing it).
- `accounts.Goal` stores only the target (user + collection). Achievement/progress/"expert" status are **computed** (did the user see every film in the Collection — the Badge computation), never stored. No status/active flag.
- **Max 3 goals per user**, enforced in application code (the goal-creation view), NOT the database — a per-user row-count cap can't be a column constraint. To add a 4th, the user must delete one (no inactive/archived state). **TODO:** implement this cap when building the goal-creation view.

## Scoring (`scoring` app)

Formula (§4 of the design doc):
```
score = Σ √(membership_count)   over every film the user has SEEN
      + Σ completion_bonus      over every Collection fully COMPLETED
```
`membership_count` = a film's row count in `collection_films`. `completion_bonus` = a function of Collection size, granted when the user has seen all of a Collection's films. The whole score is derivable from `user_films` + `collection_films` + `collections` — nothing is inherently stored.

**Display:** a Cinephilia Score (and every points figure) is ALWAYS shown to two decimal places AND with a thousands separator every three digits (e.g. `140.31`, `96.00`, `1,097.06`). Computation keeps full precision; the format is presentation-only. (The score is a sum of square roots, so it's almost never a whole number.) **The single source of truth for this format is `scoring.scoring.fmt_points(x)`** — route every user-visible points/score string through it (server side); never hand-format with `f"{x:.2f}"`. Client-side, the top-bar `CBScore` and the logger parse scores by stripping commas first (`String(s).replace(/,/g,'')`) — any new JS that reads a rendered score must do the same, since the value now contains commas.

**The honorable-mention concept has been removed** (schema + code + data, migration `catalog/0029`). There is no `is_honorable_mention` field — every `collection_films` row is a real membership and counts toward centrality, Collection size, and completion/Badges. A film that is not a real member of at least one Collection is not part of the canon and must not exist (the migration deleted all such films). Do not reintroduce honorable mentions. **This "no orphans" rule is enforced two ways:** (1) `scoring.mutations.delete_collection` prunes any film its delete just orphaned (in the same transaction, covered by the delete's score fan-out); (2) the **`prune_orphan_films`** management command is the safety net for orphans created by other paths (e.g. `remove_membership`, which intentionally does *not* auto-prune) — default deletes them **through the scoring service** (re-scoring any user who'd logged one under a `RECONCILE` event so cache/ledger/live stay consistent), `--dry-run` previews, and `--check` exits non-zero if any orphan exists. `/deploy` runs `prune_orphan_films --check` against prod as an **advisory** post-deploy gate (Stage ⑧).

**What's computed vs cached:**
- **Individual profile page → computed on demand** (no storage). Cheap for one user even at large user counts (touches only that user's `user_films` + the bounded canon). Always real-time.
- **Leaderboard / median / percentile → needs a cache**, because ranking needs every user's score at once; recomputing all users per page load doesn't scale.

**Cache = a plain `user_scores` table (NOT a materialized view).** A materialized view was rejected: its snapshot goes stale, so a user's own row *on the leaderboard* could show a slightly different number than their live profile — an unacceptable inconsistency. The plain table is kept near-current per user (below), so leaderboard and profile agree.

**How `user_scores` stays current — "Option 3 hybrid," all app-level (NO DB triggers):**
- **User logs/unlogs a film** → the code path that writes `UserFilm` (or a `post_save`/`post_delete` signal on it) **synchronously recomputes that one user's** `user_scores` row. The recompute rebuilds BOTH parts from scratch (film points + the user's full set of completed Collections), so completion bonuses "just appear" — no special "is this the last film in the Collection?" detection needed. Cheap, local, immediate.
- **Editorial change** → only **adding/removing a film in a Collection** (a `collection_films` change) moves scores; a new empty Lens or Collection is a no-op until films are involved. A `collection_films` change ripples to **every user who has seen that film** (their √membership_count rises) and may flip Collection completion → recompute the **affected users in a background job** (signal on `CollectionFilm` enqueues it). Async is safe because the score is additive (a stale score is only ever too low, never inflated). Background = a management command / cron to start; a real task queue (e.g. Celery) only later if needed.
- **Full "recompute everyone" management command** = the safety net and source-of-truth repair. Run after bulk edits, on suspected drift, or whenever the formula constants change. Makes the cache trustworthy — it can always be regenerated exactly from the live tables.

**Built since:** the event-sourced ledger (`ScoreEvent` / `ScoreEventItem`) and the profile **timeline** that reads it (`scoring/timeline.py` + the `/timeline/<slug>/` endpoint) are now built — **paginated at `PER_PAGE = 10`** rows (day+kind groups), with a "Load more" button. Also built: the profile **"Decades Explored"** heatmap — per-decade share of that decade's canon films the viewed user has seen, computed on demand (a film-year map + the seen set), rendered as a minimal horizontal coverage strip. **Still deferred:** a materialized `canon_stats` table for the global max — the ceiling ("% of max") is computed live from the canon index instead, which is cheap enough.

**Profile live regions:** the profile has three server-rendered regions that re-render after a log/unlog on the profile itself — `#live-top` (metrics/about), `#live-decades` (the coverage heatmap), and `#live-rest` (Collections Completed, timeline, watched grid). The owner-only `refresh()` in `profile.html` re-fetches the page and swaps those three by id (then re-wires tooltips), so any content placed in them stays live for free — as long as it uses **delegated** listeners (direct listeners inside a swapped region are lost, which is why the favorites editor lives *outside* them).

**Status — BUILT and tested:** `scoring.UserScore` cache table (`user` PK 1:1; `total_score`, `film_points`, `bonus_points`, `films_count`, `collections_completed`, `updated_at`; `films_count` = raw total of ALL films seen, a tally, NOT a score component); the **service layer** `scoring/mutations.py` — the single write path (log/unlog + editorial add/remove/delete-collection + weights change) that, in one transaction, recomputes the affected `UserScore` row(s) and appends the ledger; and the **`recompute_scores`** (full rebuild) + **`reconcile_ledger`** (drift detection/repair) management commands. Recompute is driven by **explicit service-layer calls from the write-path views** (`log_film`/`unlog_film` call `scoring.mutations`), **not** DB signals. Editorial fan-out is currently **synchronous** (inline in the request); a real async queue stays deferred until a change must ripple immediately.

## Public URL design (for browse views — NOT built yet)

- **Locked structure:** `/lens/<lens_slug>/` for a Lens page, `/lens/<lens_slug>/<collection_slug>/` for a Collection page. E.g. `/lens/movements/`, `/lens/movements/french-new-wave/`, `/lens/auteurs/agnes-varda/`.
- The `/lens/` prefix namespaces these so lens slugs never collide with top-level routes (`/admin/`, `/settings/`, etc.).
- **Both segments are required** because collection slugs are unique only *within* a Lens, not globally — the lens slug is the disambiguator (a Movement `noir` and a List `noir` can coexist). Do NOT use a single-segment `/lens/<collection_slug>/` form; it's ambiguous.
- Lens slug is globally unique; collection slug is unique per Lens (see Authentication/data-model notes). Not yet routed — the `/settings/` CRUD currently uses integer PKs, not slugs.
- **Slugs are internal plumbing, auto-minted, never hand-edited on `/admin`.** `Lens.save()` / `Collection.save()` derive the slug from the name on create (via `catalog.models._unique_slug` — unique globally / per-Lens), and **never regenerate an existing slug** (it anchors the `#<slug>` permalinks on `/canon` and seeds the collection's mosaic art). The `/admin` (siteadmin) console neither shows nor edits slugs — the `LensForm`/`CollectionForm` omit the field and the list views dropped the Slug column. (The older `/manage/` editorial CRUD still surfaces slugs — a separate, legacy code path.) Slugs today power the client-side `#slug` deep-links + mosaic seed; `Lens.slug` is also the stable semantic key the scoring engine branches on (`lens__slug == "movements"/"lists"`). Films have **no** general slug — only `rt_slug`, a Rotten Tomatoes external id for the reviews URL.

## Editorial voice

All user-facing editorial copy (Lens/Collection descriptions, film notes, badges, onboarding, UI microcopy) uses the **CineBrats voice**.

**Essence:** the brilliant, generous friend who's seen everything and can't wait to bring you in — not the professor lecturing down, not the gatekeeper checking your credentials.

**Five principles:**
1. **Authority from knowledge, not posture.** State things plainly and definitively; let specificity carry the weight. No "obviously," no "as any real cinephile knows."
2. **Confident and declarative.** Make real claims, take positions — curation *is* opinion. "Mumblecore is X," not "could perhaps be seen as maybe X."
3. **Accessible, never dumbed down.** Short, clear sentences; plain words over jargon, and when a term is worth teaching, make it land for a newcomer in the same breath.
4. **Warm, never snobbish.** Enthusiasm over gatekeeping. Never make a reader feel dumb for not having seen something — the point is to bring them to it.
5. **Concrete and economical.** Specific names, years, telling details; say it tight (curation-through-constraint applies to prose too).

**Touchstone:** a great repertory-cinema program note or the best Criterion liner notes — confident, warm, precise, a little in love with the films. NOT a Wikipedia stub, NOT an academic abstract, NOT a snarky listicle.

**Calibration:**
- ✅ "Mumblecore is what happened when a few broke twentysomethings pointed cheap cameras at their own lives."
- ❌ Too academic: "Mumblecore represents a paradigmatic shift in the ontology of low-budget American independent cinema."
- ❌ Hubris/gatekeeping: "Any serious cinephile knows mumblecore began with…"
- ❌ Over-hedged: "Some might argue mumblecore is perhaps a loose tendency that some films sort of share."

## Collection descriptions (four-section convention)

The Collection `description` stays a **single freeform field** (no schema change). By **convention** — not enforced — editorial copy follows four sections, written in the Editorial voice above. Convention, so deviate when a Collection warrants it.

1. **Definition** — *what it is.* The crisp, confident claim about what binds these films.
2. **Context** — *where it came from.* Who, when, where, how it emerged.
3. **Significance** — *why it matters.* Legacy, influence, what mastering it means.
4. **Links** — curated external references (each a URL + display text), 0..n. Optional.

Generalizes across all three Lenses (Movement/Auteur/List). Rendering of the sections/links within the field is a presentation concern, TBD.

> **Lens taxonomy note:** the canon uses **three** Lenses — **Movements, Auteurs, Lists**. Genres and Periods were part of an earlier five-lens design and have been **retired**. `catalog/0002_seed_lenses` still seeds all five, but **`catalog/0034_drop_retired_lenses` now deletes Genres/Periods on every `migrate`** (guarded on having no collections) — so a fresh DB (new worktree, reset) ends up with just the three, and prod stays clean. The `genres`/`periods` fallback keys were also removed from the `catalog/views.py` order/color dicts. Don't re-seed them.

## Curation guidelines

- **Collection size: aim for ~10–25 films per Collection; the single spine List ("Greatest Films of All Time") is the deliberate large exception at ~250.** This is an editorial target, NOT a schema constraint — `collection_films` imposes no min/max. Do not add a film-count constraint to the DB.
- First two Movements to build: **Mumblecore** (loose/contested recent canon — bold brand signal) and **French New Wave** (canonical anchor). Chosen as a deliberate high/low-centrality, settled/contested contrast to stress-test curation + scoring.

## Background jobs & scheduled tasks

- **Jobs are Django management commands.** The same command runs identically in dev (manual / local cron) and prod — logic lives in the app; the scheduler is just a dumb trigger.
- **Prod trigger: Heroku Scheduler** (add-on) runs commands on a schedule (daily / hourly / every-10-min, in **UTC**), each on a one-off dyno. Heroku has no free tier (post-2022), so runs consume dyno hours.
- **Jobs must be idempotent** — Heroku Scheduler is at-most-once-ish with no retries, so re-running (or a skipped run) must be safe.
- **Celery is deferred.** It needs a broker (Redis add-on) + always-on worker dyno(s) — real cost/complexity. Adopt only for genuine *triggered async* work (run-now-off-the-request, retries, fan-out), never for periodic batch jobs. Before Celery, prefer lighter queues (Django-Q2 can use the Postgres DB as its broker — no Redis; or RQ).
- **Current/planned jobs:** TMDB cache refresh (planned), score recompute on editorial change (starts as a command; graduates to a queue only if it must ripple immediately). (A YouTube-liveness job existed but was removed — collection videos will use a parameterized YouTube search link at UI time, like films.)

## AI collection pipeline (`ai` app)

- **What it is:** an admin-triggered agentic builder that creates a Collection + its Films from a prompt — two curators (Claude + GPT) → a synthesizer (Gemini) → validation → TMDB film resolution. Built and wired.
- **Execution:** runs **in-process on Python threads** (`ThreadPoolExecutor` in `ai/pipeline.py`), NOT Celery/broker/worker dyno (consistent with the Celery-deferred stance above). Progress is written to `ai.Orchestration` and polled by the admin; `reap_stalled_builds` marks builds killed by a dyno restart as failed. Works on the single always-on web dyno.
- **A build lives on the web dyno, so any dyno restart kills it mid-run** — a deploy (`git push heroku`) **or** a `heroku config:set`. Never change config or deploy while a build is running. `/deploy` enforces this: its Preflight runs `python manage.py active_builds` against prod (reaps stalled zombies, then exits non-zero if a build is genuinely in flight) and **refuses to deploy** while one is active.
- **Killing a build:** the build page (`admin/collections/build/<pk>/`) has a **"Kill job"** button (shown only while running) → `ai.pipeline.cancel_build(pk)`, which flips the job to FAILED so the UI stops immediately and the worker unwinds at its next stage boundary (`_bail_if_canceled` / `BuildCanceledError`) — **no collection is ever created after a kill**. Honest limit: a leg already deep in a long model call keeps running until that call returns (it can't be interrupted mid-flight); for an immediate hard-kill of a curation-bound build, restart the web dyno (`heroku ps:restart web -a cinebrats`).
- **The Anthropic curator is the slow/fragile leg for source-heavy Lists.** The `lists_curation` prompt tells the curator to try every named source (web-searching when a URL fails) but to **move on and curate from what it could reach** rather than hard-stopping — earlier wording demanded 100% source access and would return `[[STATUS: INSUFFICIENT]]` (→ REJECTED, no collection) when a source was JS-rendered/truncated/bot-blocked to `web_fetch`. A curator returning INSUFFICIENT surfaces as a **REJECTED** build with the reason; a curation-timeout as **FAILED**.
- **Manual List builder (for the spine / large Lists).** The single-pass two-curator flow can't honestly build a 250-film List in one call (the volume forces memory-reconstruction, which the honesty rules forbid — so a good curator refuses). For that, `admin/collections/new` → List has a **"Construct this list manually"** checkbox: it hands back the curation + synthesis prompts as copy-paste blocks (run by hand in a chat LLM, in batches — no single-pass constraint), then you **upload the resulting JSON file** and the app resolves films + creates the collection. Reuses the same `Orchestration` + build-progress/summary UI and the shared `_resolve_and_create()` (also used by the automated `_build`). Prompts `lists_manual_curation` / `lists_manual_synthesis` (seeded by `ai/0013`, **no LLM attached** — run outside the app; `PromptForm` allows LLM-less prompts). Upload JSON is the automated synthesis contract plus a top-level `name`: `{name, short_description, description, films:[{title,year,justification}], sources:[{name,url}]}`.
- **Config lives in the DB, seeded by migration** `ai/0011_seed_pipeline_config` (+ `pipeline_seed.json`): the 3 `LLM` rows (one per platform) and the prompts. Prompts are loaded by **name** at runtime (`<family>_curation` / `<family>_synthesis` for families `movement`/`auteurs`/`lists`, plus `collection_validation`) — no prompt text is hardcoded. Seeding makes the config reproducible and **survives a DB reset** (a wipe previously left prod empty because nothing was seeded).
- **Sized for the spine:** the curation/synthesis timeouts and output-token caps in `ai/pipeline.py` are tuned for the ~250-film spine List (curation up to 20 min, 32k/24k token caps; the reaper auto-tracks at curation + 5 min). Every other collection is ≤25 films and finishes in minutes, well under those ceilings — so the large limits only ever bite for the spine.
- **Secrets:** `LLM.api_key` is Fernet-encrypted at rest (`ai/fields.py`), keyed by **`FIELD_ENCRYPTION_KEY`** — a required Heroku/`.env` config var; any encrypted-field access raises without it. API keys are **entered per-environment in `/admin → LLMs`**, never committed (the seed migration leaves them blank).
- **`TMDB_API_KEY`** (env var) powers the film-resolution stage.

## Conventions established so far

- Register every new model in the Django admin by default (in the app's `admin.py`).
- **Prod env-var readiness is enforced by a system check** (`ops/checks.py`, active only when `DEBUG` is off). Missing **critical** vars (`SECRET_KEY`, `DATABASE_URL`, `FIELD_ENCRYPTION_KEY`) are Errors → they abort the release-phase `migrate` and block the deploy; missing **feature** vars (`TMDB_API_KEY`, `GOOGLE_*`, `APPLE_*`) are Warnings. When you add a new required env var, add it to the right tier there. Sign in with Apple also needs its domain-verification token served at `/.well-known/apple-developer-domain-association.txt` (from the `APPLE_DOMAIN_ASSOCIATION` env var).
- Ordering/sorting is a presentation-layer concern — do not store display-order columns in the DB. (`Collection.created_at` — added `catalog/0033`, backfilled from each collection's earliest membership — is a genuine "added to the site" timestamp, not a display-order column; the admin collections list shows it and sorts newest-first within each Lens group.)
- Apps: `catalog` (canon: lenses, collections, films, collection_films) — DONE; `accounts` (users, user_films, goals) — DONE; `scoring` (user_scores cache + `mutations.py` service layer + `ScoreEvent`/`ScoreEventItem` ledger + `timeline.py` + `recompute_scores`/`reconcile_ledger` commands) — DONE; `ai` (agentic collection-build pipeline — see its section above) — DONE; `siteadmin` (staff console) — DONE; `ops` (settings/faq/middleware) — DONE; `canon_stats` deferred (max computed live).

## Testing, linting & deployment

- **Test runner: pytest + pytest-django** (config in `pyproject.toml` `[tool.pytest.ini_options]`). Run with the venv: `./.venv/bin/pytest`. Dev tooling is pinned in `requirements-dev.txt` (never installed in prod).
- **Isolation is enforced:** the suite blocks real network (`pytest-socket`; only the DB/localhost are allowed, so an unmocked TMDB/allauth call fails loud), and time is frozen where needed (`time-machine`). Mock external services (TMDB) at the boundary — the client's single chokepoint is `catalog.tmdb._get`.
- **Data via factories** (`tests/factories.py`, factory_boy) — prefer these over hand-built fixtures. Shared fixtures (roles, pre-authed clients, `frozen_time`) live in the top-level `conftest.py`.
- **Test layout:** cross-cutting suites in `tests/` (access-control matrix, endpoints, TMDB contract, admin CRUD, migrations); per-app `tests.py`; the scoring crown jewel also has `scoring/test_properties.py` (Hypothesis invariants). The design/rationale is `docs/testing-strategy.md`.
- **Scoring is the crown jewel** — it gets the deepest testing (example + property + concurrency + mutation). When you touch scoring, add/extend tests to match.
- **Regression discipline:** every bug fix opens with a test that fails on the buggy code, then goes green with the fix.
- **Quality gates (all wired into CI, `.github/workflows/ci.yml`):**
  - Lint/format: **Ruff** (`ruff check .` + `ruff format --check .`); templates: **djLint** (`--profile=django`). Config + the security per-file-ignores live in `pyproject.toml`.
  - Security/complexity: **Qlty** (`qlty check --all` — bandit, osv-scanner, trivy, trufflehog, radarlint) + **pip-audit**. Qlty's bandit ignores mirror ruff's reviewed per-file security-ignores (`.qlty/qlty.toml`) so it surfaces only new/real findings — keep the two in sync.
  - **Branch coverage gate** (`fail_under` in `[tool.coverage.report]`) — a floor that can't drop; raise it as breadth grows. Coverage is a floor, not the goal — **mutation testing is the truth** (`scripts/mutation_battery.py`, run nightly in CI).
  - **No-assertion guard** (`scripts/check_test_assertions.py`) — fails a test that asserts nothing.
  - **`makemigrations --check`** — no un-generated migrations may land.
  - **Never weaken a gate to go green** (don't lower `fail_under`, blanket-`# noqa`, skip tests, or delete assertions); suppress only with a specific, justified, narrowly-scoped ignore.
- **Deploy: run `/deploy`** (`.claude/commands/deploy.md`) — the staged local→prod pipeline (static analysis → tests → CLAUDE.md sync → commit + push to GitHub → gated Heroku deploy → live health check → per-stage report). Prod is **Heroku app `cinebrats`**; deploys push `main`; the release phase auto-runs migrations. **Commit messages and code comments must never mention "Claude", "Anthropic", or "AI"** (global rule).
- **Slash commands are tracked** under `.claude/commands/` (so every git worktree gets them on checkout); `.claude/settings.local.json` is gitignored (personal). Note `/deploy`'s `git add -A` now also versions any `.claude/` edits.
- **Parallel work via git worktrees: run `/wt <topic>`** (`.claude/commands/wt.md`) from any checkout to create a fully-bootstrapped sibling worktree — new branch, copied `.env` (gitignored), own `.venv`, and its **own Postgres DB** (`cinebrats_<branch>`, so migrations/dev-server never clash with the shared `cinebrats_db`) + migrate. Then open a second Claude Code instance there for no-wait parallel work. **Deploy only from the main checkout** (never `/deploy` from two worktrees at once); if two branches both add a `catalog/00XX` migration, regenerate one after merging.

## UI conventions

- **Film modal — one standard component; the description is the only context-dependent part.** Clicking any film tile opens the same modal (poster, title, director · country · year, "Collections:", and the Seen / Reviews / Credits / Trailer / Analysis / Watch actions) — identical components everywhere. Each tile carries a single **`data-desc`** attribute that the modal displays; its value is decided **server-side per tile** (one source of truth), not by client logic:
  - Opened **within a Collection** (collection mosaics, goal cards) → the `CollectionFilm.justification` (falling back to the film's TMDB `overview` when the justification is blank).
  - Opened **anywhere else** (the All Films grid, the profile page) → the film's TMDB `overview`.
  Applies on `/canon` and `/profile`. (The modal markup/JS still lives in two copies — `discover.html` inline and `templates/partials/_film_modal*.html`; keep the two in sync until they're consolidated.) The shared modal opens via a **document-level delegated `[data-film]` click handler** — any element carrying the `data-film` + `data-*` payload opens it. The **profile score-timeline** uses this: a film subject is a `data-film` trigger (payload attached server-side by `accounts.views._enrich_timeline_films`, on both the first render and the "load more" endpoint), so **clicking a timeline film opens the modal, not TMDB**; collection subjects stay `#slug` links. TMDB now lives only *inside* the modal (the poster link).
- **Navigation:** the top nav is Logger · Canon · **Community**. The Guide (FAQ, `/guide/`) moved out of the nav to a fixed, subtle **`?` button** bottom-right on every `base.html` page (`.guidefab`, same stroke-icon family as the /canon tools) — **shown only to authenticated users** (the guide is member-only) and hidden on `/guide/` itself. **Community (`/community/`) is a placeholder stub** (`community.html`, "coming soon") — member-only via the default-deny middleware; build it out when the feature is defined.
- **Logged-out visitors on a public profile** get a showcase-and-funnel treatment (`profile.html`, gated on `not user.is_authenticated`): member-only links (`/canon…`, `/logger…`) are **neutralized to plain text client-side** (they'd bounce to the homepage) and the film tiles are made non-interactive — **but the navbar is left untouched** (the neutralizer skips `.topbar`). A dismissible **sign-up pitch toast** (bottom-left) links to the homepage.
- **Analytics: Umami Cloud** (cookieless, first-party — generally no consent banner needed). The tracker is `templates/partials/_analytics.html` (included by `base.html` + the standalone `home.html`), loading **only when `UMAMI_WEBSITE_ID` is set** (a feature env var in `ops/checks.py`; `UMAMI_SRC` defaults to the cloud script). It exposes the null-safe **`window.cbTrack(name, props)`** — always call events through it. **Funnel events** wired into the existing flow: `pitch_opened` + `signup_click{provider}` (homepage), `reached_10_films{same_session}` (logger, onboarding 1→2), `reached_3_goals` (canon, 2→3), `reached_profile` (owner's profile). `/admin` is not tracked (own base template). Data lives in **Umami's own dashboard** — we deliberately do **not** reproduce it; the siteadmin **Links** page (`/admin/links/`, `siteadmin.views.links_list`) just links out to it (the Umami URL is built from `UMAMI_WEBSITE_ID`). Add more external-tool links there.

- **Toasts, not banners, for all flash/feedback messages.** Every user-facing status message — including Django `messages`-framework flashes (success/error/info/warning) — must render as the **standard toast**: a dark pill anchored bottom-left with a small status-colored dot (green = ok, red = error), auto-dismissing. Never render these as inline alert/banner boxes.
  - Public pages: the shared partial `templates/partials/_message_toasts.html` (included by `base.html` and `base_pico.html`) auto-renders `messages` as toasts using the `.toast` styles. Film-log feedback uses the page-level `CBToast`.
  - Admin console: `siteadmin/base.html` renders `messages` via `window.admToast(text, tag)` (the `.cbtoast` element).
  - Do **not** add new banner/alert styling for messages; route feedback through the existing toast. (Inline *form-field validation errors* shown next to their field are a separate thing and stay inline.)
- **Film-log score feedback is wired once, centrally — pages inherit it via events.** `base.html` owns `CBScore.roll(score, pct)` (the top-bar Cinephilia Score: **always** glow/swell, plus fireworks **only when the score rose**) and listens for the `cb:film-logged` / `cb:film-unlogged` document events, calling `roll()` with the server response in `detail.resp`. So a **log** raises the score → fireworks; an **unlog** lowers it → glow only. Any log/unlog action (the shared `partials/_film_modal_js.html`, or any future page) just does its fetch and **dispatches the standard event** — never call `CBScore.roll`/`CBFireworks.burst` or a per-page score-bump directly. A new page that includes the shared film-modal partial inherits the whole behavior for free.
- **`/canon` browse aids (search · random-collection · filter/sort) are client-side, off the already-rendered DOM — no extra server payload.** The three pinned top-right tools in `templates/discover.html` all read the collection cards / film tiles that are already on the page: the **search** modal scans `.coll` names + `[data-film-id][data-title]` tiles; the **filter/sort** funnel shows/reorders `.coll` cards (each stamped with `data-decades`/`data-completed`/`data-sort-name`/`data-min-year`/`data-max-year`, plus `data-spine` for the spine, which always sorts first); the **random-collection** slot machine draws from a small `random-pool` JSON of not-yet-completed, non-spine collections. Deep-links to a collection use `#<slug>` (the global permalink handler scrolls to + expands it). Keep new browse features DOM-driven rather than adding server round-trips. Per-film `collections_json` is a list of `{name, slug}` objects (the film modal links each collection).
- **Editorial timeline rows carry an `info` explanation.** `scoring/timeline.py` sets a per-row `info` string for editorial events (the `_EDITORIAL` kinds) explaining what the site did and the score impact; the profile timeline (server render + "load more" JSON) shows it as an `ⓘ` `data-tip` on editorial rows only. User events (`FILM_LOGGED`, completions) get no icon.
- **Displayed timestamps render in the viewer's browser-local timezone.** The DB is always UTC (see Time/timestamps); localization is presentation-only. Wrap every displayed datetime as `<time datetime="{{ v|date:'c' }}" data-localtime="KEY">{{ v|date:"…" }}</time>` — the server text is the UTC fallback (shown if JS is off), and the shared `templates/partials/_localize_timestamps.html` JS (included by `base.html` and `siteadmin/base.html`) rewrites it to the browser's timezone. `KEY` ∈ `date` · `datetime` · `datetime-sec` · `datetime24` · `time` (join is " · "). Never print a bare `|date` datetime without this wrapper, and never hardcode a "UTC"/tz label beside a localized value. **Exception:** a value already bucketed by UTC *calendar day* is a `date`, not a datetime — don't wrap it (localizing would shift the day). The profile score-timeline row (`scoring/timeline.py` `r.when`, and its "load more" JSON) is the one such case; it stays UTC-day-based until the bucketing itself is made per-viewer.
- **Tooltips — two standards, and NEVER the native `title=`.** When a tooltip *is* wanted, use one of these (both shared in `templates/partials/_tooltips.html`, included by every base template, so they work on any page with no per-page CSS/JS):
  - **Simple, single value** → add `data-tip="your text"` to any element. A shared floating pill (`.tip`) renders it.
  - **Complex / itemized** (header + list) → the `.tip-rich` markup pattern: `.tip-rich__wrap` (focusable trigger) wrapping the value, containing a `.tip-rich` box with an optional `.tip-rich__head` and a `<ul>`.
  - Both trigger on **hover + keyboard focus + tap** by default (accessible to mouse, keyboard, and touch). The `data-tip` script also mirrors the text into `aria-label` for screen readers.
  - **A tooltip must never change the cursor.** No `cursor:help` (or any cursor change) on a tooltip trigger — the cursor stays whatever it would otherwise be.
  - **Never use the native `title=""` attribute** for tooltips — it's the browser's slow/ugly default with no focus/touch support. For a *disabled* control (which fires no events), put `data-tip` on a wrapping element instead.
- **Do not create help text in UIs you build unless asked.** Do not create or add help text or tooltips unless specifically asked to. No `help_text` on model/form fields, no `title=`/tooltip attributes, no explanatory sub-labels, no `.form-text` hints under inputs — unless the request explicitly calls for them. (When a tooltip *is* requested, it must follow the standards above.)
- **Django `{# #}` comments MUST be single-line.** A newline between `{#` and `#}` isn't parsed as a comment — Django renders the whole thing as literal text. On a standalone page that doesn't extend `base.html` (e.g. `home.html`) this leaks visibly into the page. Use `{% comment %}…{% endcomment %}` for any multi-line template comment.
