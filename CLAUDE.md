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

**Display:** a Cinephilia Score is ALWAYS shown to two decimal places, even when the fractional part is `.00` (e.g. `140.31`, `96.00`). Computation keeps full precision; the two-decimal format is presentation-only. (The score is a sum of square roots, so it's almost never a whole number.)

**Honorable mentions are excluded from ALL scoring.** A `collection_films` row with `is_honorable_mention=True` is a film the Collection references but is deliberately not part of. Every scoring query MUST filter it out: it does not count toward a film's `membership_count`/centrality, it does not count toward Collection size or completion/Badges, and seeing an honorable-mention film earns the user nothing for that membership. (It's still a real Film; if that same film is a *real* member of some other Collection, that other membership counts normally.)

**What's computed vs cached:**
- **Individual profile page → computed on demand** (no storage). Cheap for one user even at large user counts (touches only that user's `user_films` + the bounded canon). Always real-time.
- **Leaderboard / median / percentile → needs a cache**, because ranking needs every user's score at once; recomputing all users per page load doesn't scale.

**Cache = a plain `user_scores` table (NOT a materialized view).** A materialized view was rejected: its snapshot goes stale, so a user's own row *on the leaderboard* could show a slightly different number than their live profile — an unacceptable inconsistency. The plain table is kept near-current per user (below), so leaderboard and profile agree.

**How `user_scores` stays current — "Option 3 hybrid," all app-level (NO DB triggers):**
- **User logs/unlogs a film** → the code path that writes `UserFilm` (or a `post_save`/`post_delete` signal on it) **synchronously recomputes that one user's** `user_scores` row. The recompute rebuilds BOTH parts from scratch (film points + the user's full set of completed Collections), so completion bonuses "just appear" — no special "is this the last film in the Collection?" detection needed. Cheap, local, immediate.
- **Editorial change** → only **adding/removing a film in a Collection** (a `collection_films` change) moves scores; a new empty Lens or Collection is a no-op until films are involved. A `collection_films` change ripples to **every user who has seen that film** (their √membership_count rises) and may flip Collection completion → recompute the **affected users in a background job** (signal on `CollectionFilm` enqueues it). Async is safe because the score is additive (a stale score is only ever too low, never inflated). Background = a management command / cron to start; a real task queue (e.g. Celery) only later if needed.
- **Full "recompute everyone" management command** = the safety net and source-of-truth repair. Run after bulk edits, on suspected drift, or whenever the formula constants change. Makes the cache trustworthy — it can always be regenerated exactly from the live tables.

**Deferred:** the event-sourced ledger (`score_events` / `score_event_items`) for the 0→current score *timeline* is NOT built yet — it's the only thing un-computable from current state, but it's heavy and the formula constants (completion-bonus size, ~75/25 film/bonus split) are still unresolved, so materializing history under numbers that will change is premature. Build it when the timeline UI is built and the formula is tuned. `canon_stats` (global max for "% of canon") likewise deferred.

**Status:** `scoring.UserScore` table built (`user` PK 1:1; `total_score`, `film_points`, `bonus_points`, `films_count`, `collections_completed`, `updated_at`). `films_count` = raw total of ALL films seen (collection-agnostic, includes honorable mentions) — a tally, NOT a score component. The recompute logic, `UserFilm`/`CollectionFilm` signals, background job, and recompute-everyone management command are NOT built yet — that's application code, pending.

## Public URL design (for browse views — NOT built yet)

- **Locked structure:** `/lens/<lens_slug>/` for a Lens page, `/lens/<lens_slug>/<collection_slug>/` for a Collection page. E.g. `/lens/movements/`, `/lens/movements/french-new-wave/`, `/lens/genres/giallo/`.
- The `/lens/` prefix namespaces these so lens slugs never collide with top-level routes (`/admin/`, `/settings/`, etc.).
- **Both segments are required** because collection slugs are unique only *within* a Lens, not globally — the lens slug is the disambiguator (a Genre `noir` and a List `noir` can coexist). Do NOT use a single-segment `/lens/<collection_slug>/` form; it's ambiguous.
- Lens slug is globally unique; collection slug is unique per Lens (see Authentication/data-model notes). Not yet routed — the `/settings/` CRUD currently uses integer PKs, not slugs.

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

Generalizes across all five Lenses (Genre/Movement/Period/Auteur/List). Rendering of the sections/links within the field is a presentation concern, TBD.

## Curation guidelines

- **Collection size: aim for ~10 films, but vary per Collection when warranted.** This is an editorial target, NOT a schema constraint — `collection_films` imposes no min/max. Do not add a film-count constraint to the DB.
- First two Movements to build: **Mumblecore** (loose/contested recent canon — bold brand signal) and **French New Wave** (canonical anchor). Chosen as a deliberate high/low-centrality, settled/contested contrast to stress-test curation + scoring.

## Background jobs & scheduled tasks

- **Jobs are Django management commands.** The same command runs identically in dev (manual / local cron) and prod — logic lives in the app; the scheduler is just a dumb trigger.
- **Prod trigger: Heroku Scheduler** (add-on) runs commands on a schedule (daily / hourly / every-10-min, in **UTC**), each on a one-off dyno. Heroku has no free tier (post-2022), so runs consume dyno hours.
- **Jobs must be idempotent** — Heroku Scheduler is at-most-once-ish with no retries, so re-running (or a skipped run) must be safe.
- **Celery is deferred.** It needs a broker (Redis add-on) + always-on worker dyno(s) — real cost/complexity. Adopt only for genuine *triggered async* work (run-now-off-the-request, retries, fan-out), never for periodic batch jobs. Before Celery, prefer lighter queues (Django-Q2 can use the Postgres DB as its broker — no Redis; or RQ).
- **Current/planned jobs:** TMDB cache refresh (planned), score recompute on editorial change (starts as a command; graduates to a queue only if it must ripple immediately). (A YouTube-liveness job existed but was removed — collection videos will use a parameterized YouTube search link at UI time, like films.)

## Conventions established so far

- Register every new model in the Django admin by default (in the app's `admin.py`).
- Ordering/sorting is a presentation-layer concern — do not store display-order columns in the DB.
- Apps: `catalog` (canon: lenses, collections, films, collection_films) — DONE; `accounts` (users, user_films, goals) — DONE; `scoring` (user_scores) — table built, logic pending; ledger/canon_stats deferred.
