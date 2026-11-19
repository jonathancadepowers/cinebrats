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

- Postgres only (dev and prod). DB: `cinebrats_db`, user `cinebrats_user`; credentials in gitignored `.env`. Local dev server details (Postgres 17 via launchd, **port 5433**) are under "Local Postgres (dev)" at the end of this file.
- Never commit database files or dumps (`*.sqlite3`, `*.db`, `*.sql`, `*.dump`) or `.env`.

## Authentication

- Custom user model: `accounts.User` (thin `AbstractUser` subclass). `AUTH_USER_MODEL = 'accounts.User'`. Always reference via `settings.AUTH_USER_MODEL` / `get_user_model()`, never import the class directly.
- **Identify users by the surrogate integer primary key (`User.id`) everywhere.** Every user reference is a FK/OneToOne to `AUTH_USER_MODEL` (→ `id`) — never store, join on, or key by email. `email` is the login field (`USERNAME_FIELD`) and a human-readable display label only; it can change (it comes from the OAuth provider), so it must never be used as an identifier, FK target, dict/JSON key, URL segment, or stored reference. Using `email` as a *search field* (e.g. admin `search_fields`) or for authentication is fine — those aren't identity keys. Public profiles are addressed by the separate, unique `profile_slug`, not email.
- Auth is third-party (Google/Apple) via `django-allauth` **plus a passwordless email magic-link** (below). No passwords are ever collected or stored; frictionless sign-up.
- **Passwordless email sign-in (magic links) — BUILT (`accounts/magiclink.py`, `accounts.MagicLinkToken`).** The third option alongside Google/Apple, added because users were bailing at the OAuth-only sign-up. Flow: a visitor enters their email → `POST /accounts/email/` (`magic_link_request`, public, JSON or no-JS form) mints a token and emails a one-time link that **expires in 1 hour** → clicking `GET /accounts/email/verify/<token>/` (`magic_link_verify`) burns the token (single-use), **gets-or-creates the `User` by `email__iexact`** (a fresh account gets `create_user(email=…)` → `is_staff=False`, auto `profile_slug`/`avatar`/`onboarding_state=2`), upserts a **verified allauth `EmailAddress`** (so a later Google/Apple sign-in with the same email links to the same account), logs in with allauth's backend, fires `user_signed_up` for new accounts (so the `cb_signed_up` analytics conversion runs exactly as for social), and lands on `/canon/`. **`MagicLinkToken` stores only the SHA-256 hash of the raw token** (never the raw link) + `email` + a sanitized same-host `next_url` (open-redirect guarded) + a bounded `guest_payload` JSON; `issue()`/`consume()` (row-locked, atomic) are the API. **Guest data is carried through the link** (films/goals/taste-answers captured at request time, applied server-side on verify via the shared `catalog.views.apply_guest_import`) so a guest who rated films converts even when the email opens in a *different* browser than they rated in — idempotent, so the same-browser client flush re-running it is a no-op. Abuse backstops: **5 links/email/hour** (DB count) + **20/IP/hour** (cache), and a send failure pushes an `ops.InfraNotification` (best-effort) + shows a soft error, never a 500. Email goes out via the existing Resend SMTP transport (`RESEND_API_KEY`; console backend in dev). The **"Continue with email (no password needed)"** button is a shared parameterized partial `partials/_email_signin.html` (+ once-per-page controller `partials/_email_signin_assets.html`) wired into every sign-in surface: the site-wide `_signin_modal.html`, the `/logger` pairing-results modal (`paired=True`, reusing `window.__cbStashPaired`), and the `home.html` (`/welcome`) hero. Tested in `tests/test_magic_link.py`.
- **A member is known by their USERNAME (`profile_slug`) and nothing else — no first or last name is stored or shown, anywhere.** The inherited `AbstractUser` `first_name`/`last_name` columns stay (dropping them means leaving `AbstractUser`) but are never written: the settings form has no name fields, `SocialAccountAdapter.populate_user` blanks what Google/Apple hand over before the account is saved, the magic-link guest payload and `apply_guest_import` carry no name, and `accounts/0054` blanked whatever had been stored. `User.get_full_name()` / `get_short_name()` / `display_name` all answer with the username, so anything that still asks for "the member's name" gets the right thing (the admin templates' `get_full_name|default:email` included). **How the username is set, per sign-up path:** every path mints it the same way, in `User.save()` on create, from the email's local-part (`base_profile_slug`, uniqued with a numeric suffix) — Google/Apple via allauth's `save_user`, the magic link via `create_user(email=…)`. Nothing asks for it during sign-up (social auth can't, and the email form shouldn't gate on it); the **welcome toast's first chore links to `/settings/#username-subbox`**, where "My username" leads the CineBrats Profile card and `validate_profile_slug` + the live `username_check` govern a change. **Badges and share cards print the username:** collection plates render per viewer from the stored `{MEMBER}` placeholder, so no re-mint was needed; the master plate is on-demand; the PNG share cards are keyed by `accounts.views._card_version(profile)` — `CARD_VERSION` plus the moment the member's score last moved — in the cache AND as a `?v=` on every link to them (`og:image`, the download item), so neither our cache nor Cloudflare's day-long edge cache serves a stale card. **Bump `CARD_VERSION` whenever a card's figures or wording change.** Tested in `tests/test_username_identity.py`.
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

**Points come from the canon and nowhere else — `base_z = 0`.** A film earns you
points *because* it belongs to Collections; a film in none is worth exactly
0.00. This is the premise the site rests on, so it lives in the formula rather
than in a filter: `ScoringWeightsVersion.base_z` defaults to **0.0**, so a
personal log of a non-canon film (and a `orphaned_via_campaign` film) moves no
score and writes a **zero-delta ledger item** — a real record of the action that
`scoring/timeline.py` filters out of the **Scoring Timeline** (the Activity feed
still shows it). Do not reintroduce a per-film base. Because points now come
*only* from memberships, **every Lens must carry weight** or a film could be in
the canon and still score nothing: **`auteur_weight` (0.15)** was added alongside
— deliberately the smallest, since a great director doesn't by itself make a film
essential — so the ordering is Auteur < Movement < List < spine. Weights rows are
immutable,
so a database created before this carries the old `base_z = 1.0` version and is
moved over by the idempotent **`apply_canon_only_weights`** command, which routes
through `mutations.apply_weights` (new version + all-user recalibration + one
`weights_changed` ledger event, so `reconcile_ledger` stays at zero drift).
Tested in `scoring/tests.py::CanonOnlyScoringTests` / `CanonOnlyWeightsCommandTests`.
`membership_count` = a film's row count in `collection_films`. `completion_bonus` = a function of Collection size, granted when the user has seen all of a Collection's films. The whole score is derivable from `user_films` + `collection_films` + `collections` — nothing is inherently stored.

**Display:** a Cinephilia Score (and every points figure) is ALWAYS shown to two decimal places AND with a thousands separator every three digits (e.g. `140.31`, `96.00`, `1,097.06`). Computation keeps full precision; the format is presentation-only. (The score is a sum of square roots, so it's almost never a whole number.) **The single source of truth for this format is `scoring.scoring.fmt_points(x)`** — route every user-visible points/score string through it (server side); never hand-format with `f"{x:.2f}"`. Client-side, the top-bar `CBScore` and the logger parse scores by stripping commas first (`String(s).replace(/,/g,'')`) — any new JS that reads a rendered score must do the same, since the value now contains commas.

**The honorable-mention concept has been removed** (schema + code + data, migration `catalog/0029`). There is no `is_honorable_mention` field — every `collection_films` row is a real membership and counts toward centrality, Collection size, and completion/Badges. Do not reintroduce honorable mentions.

**Orphan films — NEVER DELETE a film (revised for campaigns; see `docs/campaigns-plan.md` §8).** A film in zero collections is out of the **canon**, but the `Film` row (and its `UserFilm` ratings) is **always kept** — never deleted — so ratings survive and the PK stays stable for a later re-add (a community campaign can remove a film and another can add it back; it must stay the same id). Nothing in the codebase deletes films: `scoring.mutations.delete_collection` no longer prunes, the `prune_orphan_films` command is now a **detector only** (it reports, never deletes), and there is no deleting `prune_orphan_films` service function (replaced by `scoring.mutations.unflagged_orphan_film_ids()`, read-only).
- **`catalog.Film.orphaned_via_campaign`** flags a film a campaign orphaned. Flagged films are **excluded from the canon everywhere**: `catalog_index`/`value`/`max_score` (`scoring/scoring.py` filters `orphaned_via_campaign=False`, which cascades through scores + counts), the All Films grid, the homepage reel, `/canon` stats, the profile watched-grid/heatmap/counts/avg-rating, and the community leaderboard film count. When you add a new place that pulls from or counts the films table, exclude `orphaned_via_campaign=True`. Enact **flags the film before the membership fan-out** so the removal shows the full score drop on affected Timelines; a re-add clears the flag.
- **Integrity check:** an orphan is a film that **was once in a collection and no longer is** — `Film.ever_in_canon` (`catalog/0044`, set by `CollectionFilm.save` on create and never cleared; backfilled from current memberships, flagged orphans, and the ledger's membership events in `scoring/0011`) with no membership left. A film that was NEVER in a collection is not an orphan: members search for, log and add to Tracks any film they like, and the alert used to fire on every one of them (4,386 on prod). A log or a Track therefore neither raises nor excuses the alert. **A membership created with `bulk_create` skips `save` and would not set the flag** — create memberships through `get_or_create`/`create`, as both write paths do. A *flagged* orphan is a normal, expected state. An **unflagged** orphan (e.g. left by an admin `delete_collection`, or a mis-resolved film removed from its only collection) is an **alert** — `prune_orphan_films --check` exits non-zero if any exists (an admin resolves it by re-adding the film to a collection; never by deleting). `/deploy` runs `prune_orphan_films --check` against prod as an **advisory** post-deploy gate (Stage ⑧); `tests/test_prune_orphans.py` covers the flagged-vs-unflagged rule.

**The cached canon index is shape-checked — read this before adding a key.**
`get_canon_index()` caches `catalog_index()`'s dict under `canon_index:v{CanonVersion}`,
and the cache is **DatabaseCache, so it SURVIVES A DEPLOY**. CanonVersion tracks
*data* changes, not the dict's *shape*, so a release that adds a key used to read
the previous release's dict and `KeyError` on the new key — this took `/guide`
down in production (`canon_film_ids`). Every key is now declared in
`scoring.scoring._INDEX_KEYS`, and an entry whose keys don't match exactly is
treated as a miss and recomputed. **If you add, rename or remove a key in
`catalog_index()`, update `_INDEX_KEYS`** — `scoring/tests.py::CanonIndexCacheShapeTests`
fails if you don't, and also covers the stale-entry and junk-entry paths.

**What's computed vs cached:**
- **Individual profile page → computed on demand** (no storage). Cheap for one user even at large user counts (touches only that user's `user_films` + the bounded canon). Always real-time.
- **Leaderboard / median / percentile → needs a cache**, because ranking needs every user's score at once; recomputing all users per page load doesn't scale.

**Cache = a plain `user_scores` table (NOT a materialized view).** A materialized view was rejected: its snapshot goes stale, so a user's own row *on the leaderboard* could show a slightly different number than their live profile — an unacceptable inconsistency. The plain table is kept near-current per user (below), so leaderboard and profile agree.

**How `user_scores` stays current — "Option 3 hybrid," all app-level (NO DB triggers):**
- **User logs/unlogs a film** → the code path that writes `UserFilm` (or a `post_save`/`post_delete` signal on it) **synchronously recomputes that one user's** `user_scores` row. The recompute rebuilds BOTH parts from scratch (film points + the user's full set of completed Collections), so completion bonuses "just appear" — no special "is this the last film in the Collection?" detection needed. Cheap, local, immediate.
- **Editorial change** → only **adding/removing a film in a Collection** (a `collection_films` change) moves scores; a new empty Lens or Collection is a no-op until films are involved. A `collection_films` change ripples to **every user who has seen that film** (their √membership_count rises) and may flip Collection completion → recompute the **affected users in a background job** (signal on `CollectionFilm` enqueues it). Async is safe because the score is additive (a stale score is only ever too low, never inflated). Background = a management command / cron to start; a real task queue (e.g. Celery) only later if needed.
- **Full "recompute everyone" management command** = the safety net and source-of-truth repair. Run after bulk edits, on suspected drift, or whenever the formula constants change. Makes the cache trustworthy — it can always be regenerated exactly from the live tables.

**Built since:** the event-sourced ledger (`ScoreEvent` / `ScoreEventItem`) and the profile **timeline** that reads it (`scoring/timeline.py` + the `/timeline/<slug>/` endpoint) are now built — **paginated at `PER_PAGE = 10`** rows (day+kind groups), with a "Load more" button. Also built: the profile **"Decades Explored"** heatmap — per-decade share of that decade's canon films the viewed user has seen, computed on demand (a film-year map + the seen set), rendered as a minimal horizontal coverage strip. **Still deferred:** a materialized `canon_stats` table for the global max — the ceiling ("% of max") is computed live from the canon index instead, which is cheap enough.

**Scoring Simulator (`/settings`) — BUILT:** a read-only "what-if" calculator (nothing persisted), powered by **`scoring.simulator_data(user)`**. It surfaces the user's current score/max/% plus the **canon-wide average film value** (Σ film values ÷ film count) and, per Collection, the **exact** score gain from finishing it (reusing `points_to_finish`). Rendered as a collapsible `.setcard` on `/settings` with three tools — complete-a-Collection (exact delta), reach-a-target-score, reach-a-target-% (the last two estimate films-needed off the canon-wide average, ignoring completion bonuses — noted in the UI as a ballpark). All interactive math is client-side off `data-*` attributes. **Two traps the films-needed estimate fell into, both fixed:** the canon-wide average must be taken over **`idx["canon_film_ids"]`, never `idx["value"]`** — the latter holds every scored film including the ones in no collection worth 0.00, which on prod meant 1,658 zeroes against 1,099 real films and a mean a third of the truth; and the estimate is **capped at `films_unseen`**, since no target can need more films than the canon has left. Together they had "100% of the canon" asking for 2,660 films when the canon held 1,099. Tested in `scoring/tests.py::SimulatorTests`.

**The resonance bands live in `accounts/bands.py` — `RATING_BANDS` + `band_index(rating)` — and BOTH BOUNDS ARE INCLUSIVE AND EXACT TO TWO DECIMALS.** That is the whole design: `UserFilm.rating` is a `DecimalField(decimal_places=2)`, so 0.74 is the largest value below 0.75 and the four bands tile 0–1 without sharing an edge. The table used to end its top band at a **1.001** sentinel, which read correctly in Python and WRONGLY in SQL — Django **quantizes a lookup value to the field's `decimal_places`**, so `rating__lt=1.001` became `rating < 1.00` and silently dropped every film rated exactly 1.00. That is how the "Films Watched" expander broke (the 1.00s sort first and filled the 50 the page shows, then the expander sliced `[50:]` out of a set excluding them). With an exact inclusive pair the same two numbers are right in both languages, so a band CAN be filtered in the database — `/logger`'s RATED filter does, while the profile keeps bucketing in Python through `accounts.views._watched_band_ids`, and `tests/test_logger_edit.py::TestTheBandsOffered` asserts the two agree film-for-film. **Two surfaces, one definition — add a third by importing `accounts.bands`, never by restating the bounds.** `accounts.views._RATING_BANDS` is that table zipped with this page's colours (`_BAND_SKINS`), nothing more. Tested in `tests/test_rating_bands.py` + `tests/test_activity_lazy_load.py`. The printed range still reads high-first and shows the band's conceptual quartile edges ("0.75 – 0.50"); the higher band takes the shared value. **A band's header prints its SIZE at the right edge** (`.watchgroup__n`, "60 Films") and that figure is the whole band, never the tiles on screen: only the first 50 render and the rest arrive behind "Show all", so a count taken from the DOM would read 50 until someone expanded it and then change under them.

**Every strip of films reads CHRONOLOGICALLY by release date, left to right** — the Goals poster strips (the `goal_recs` builder in `catalog/views.py`) and the Canon Progress tick strips (`accounts.views._home_canon`). Both used to re-sort seen-first, which split a strip into a block of colour and a block of grey and threw away the collection's own shape; seen/unseen is carried per item and styled from live state, so the sort need not encode it. **A count of FILMS on the Canon tab is a SET, never a sum of collection sizes** — `_home_canon`'s headline and per-Lens totals summed each collection's size, so a film in three collections was three films and the tab read "203 of 1,516" under a header reading "135 of 1,120"; `size_sum` survives only to scale the segment bar. Tested in `tests/test_profile_share.py::TestTheCanonTabCountsEachFilmOnce`. **A tick's `on` flag must be per-FILM (`fid in seen_ids`), never positional** — it was `i < seen`, which only held while the seen films sat at the front and would light the wrong marks once they interleave. Truncation keeps the collection's shape rather than its head: the Goals poster strips take the EARLIEST 24, and a Canon Progress strip too long for the track ships a **random sample** of `TICKS_MAX` films (seeded `Random(collection_id)`, so it is the same sample on every load) and then sorts THAT sample chronologically. The sample exists because **every mark on the Canon tab is one fixed size** — a mark always stands for exactly one film, so a 250-film collection cannot shrink its marks to fit; it shows as many whole marks as the track holds. The true counts print beside the strip either way.

**Profile live regions:** the profile has three server-rendered regions that re-render after a log/unlog on the profile itself — `#live-top` (metrics/about), `#live-decades` (the coverage heatmap), and `#live-rest` (Collections Completed, timeline, watched grid). The owner-only `refresh()` in `profile.html` re-fetches the page and swaps those three by id (then re-wires tooltips), so any content placed in them stays live for free — as long as it uses **delegated** listeners (direct listeners inside a swapped region are lost, which is why the favorites editor lives *outside* them).

**Status — BUILT and tested:** `scoring.UserScore` cache table (`user` PK 1:1; just `total_score` + `updated_at` — the earlier `film_points`/`bonus_points`/`films_count`/`collections_completed` columns are gone; every breakdown is derived on demand, so don't assume them); the **service layer** `scoring/mutations.py` — the single write path (log/unlog + editorial add/remove/delete-collection + weights change) that, in one transaction, recomputes the affected `UserScore` row(s) and appends the ledger; and the **`recompute_scores`** (full rebuild) + **`reconcile_ledger`** (drift detection/repair) management commands. Recompute is driven by **explicit service-layer calls from the write-path views** (`log_film`/`unlog_film` call `scoring.mutations`), **not** DB signals. Editorial fan-out is currently **synchronous** (inline in the request); a real async queue stays deferred until a change must ripple immediately.

## Public URL design (for browse views)

- **A collection has a PUBLIC page of its own, `/c/<slug>/`, and members reach the same collection through a drill-in.** (This reverses an earlier decision: for a while there was no standalone page and a collection lived only as a hash on `/canon/`, which no search engine can index.) The public page and the drill-ins render ONE body, `partials/_collection_detail_body.html`, so they cannot drift.
  - **`/canon/`** (`catalog.CanonView` → `canon.html`, name `canon`) is the **public introduction**: a stable `<h1>`, a metrics row, then **one card per collection** — name plus a quiet Lens mark, nothing else — which is a plain link to that collection's own page, `/c/<slug>/`. It carries **no viewer data at all**, so it reads the same signed in or out. Cards are **shuffled per request** via `_interleave_by_lens`, which deals each Lens across the sequence at its own stride. A card's colour is its Lens (`CANON_CARD_COLORS` — three muted tones, one per Lens, so colour is information); ink is computed by `_readable_text`, never stored. It carries the SEO metadata (title/description/canonical/OG + a JSON-LD `ItemList`, whose per-collection `url` is that collection's page). ~104KB.
  - **There is no `/canon/browse/`.** The member browse tool that used to live there (statbox, My Goals, per-Lens meters, seen chips, film mosaics, search/random/filter, All Films) is **deleted** — view, template (`discover.html`), route, and its test suites. A member's own progress through the canon lives on **their page's Canon tab** (`/<slug>/#canon`), and `/canon/` is the only canon surface, carrying no viewer data for anyone. The logged-out extras that rode on browse — the learn-more toast, the pitch modal and the `public_canon_view` funnel event — moved to `canon.html`.
  - **Any member-page tab can be deep-linked by hash** (`#canon`, `#badges`, `#film-log`, `#tracks`, `#taste`, `#activity`), validated against the tabs that exist so a stray hash can't blank the page. The onboarding toast and the empty-state nudges use it.
  - When you move a canon landing point, check all four: the post-login redirect, the onboarding toast (`{% url 'my_profile' %}#canon`), the magic-link default (`/`) and the paired-signup reload in `base.html` (`/profile/#canon`). Tested in `tests/test_canon_page.py`.
- **`/c/<slug>/` is the collection's public page** (`catalog.views.collection_page` → `collection_page.html`), Part 2 of the search-pages work; the film pages (`/f/<tmdb_id>/`, see Watch Guides) are Part 1 and the rebuilt `/canon/` hub is still to come. Open to anyone, in `PUBLIC_URL_NAMES`, and under the `/c/` prefix the returning-member redirect already exempts.
  - **One body, two frames.** The page includes `partials/_collection_detail_body.html` with `public_page=True` and no viewer data. That flag changes exactly two things: the collection's `short_description` as a deck under the title, and **each film title is a plain `<a>` to that film's page** (`row["page_url"]`, set in `collection_films_context`) in place of the pop-up trigger. That link is how a visitor, and a crawler, gets from a collection to its Watch Guides. The fragment never sets the flag, so the drill-ins keep the pop-up (`tests/test_collection_page.py::TestMembers`).
  - **A signed-in member is redirected to the collection in their OWN drill-in** (`/<slug>/#/c/<collection>`), exactly as on a film page; `?public=1` shows a member the page as a stranger gets it.
  - **What a search engine reads** comes from `_collection_seo`: a Movement or Auteur is titled "`<Name>: <N> Essential Films`", a List by its own name; the description is the collection's `short_description`; the JSON-LD is an `ItemList` of the film pages plus a `BreadcrumbList`. The whole essay is in the HTML, not only the part above "Show more".
  - **`collection_fragment`** (name `collection_fragment`) is still the JSON endpoint the member drill-in fetches (its `?public=1` mode is no longer used by any page). **`collection_films`** is the campaign-refresh endpoint, unrelated.
  - **`/canon/` no longer swaps a collection in.** Its cards are plain links to `/c/<slug>/`, the detail panel and its script are gone, and a link to a collection's OLD address (`/canon/#/c/<slug>`, which only the page's own script can read) is forwarded with `location.replace`. `templates/onboarding.html` still writes that old form and relies on the forward.
  - **Every producer of a collection link writes `/c/<slug>/`:** the film pop-up's "Appears in" links, the top bar's search, the Scoring Timeline's collection subjects, `/community`, and the `[[coll:<slug>]]` editorial token (`ops.templatetags.cb_markdown.coll_links`). The member page still intercepts `data-cdx` and drills in place, so for a member on their own page nothing navigates.
  - **Links that travel (Part 3).** Three things make a shared link land on the public page instead of a member's drill-in address (`/<member>/#/c/…`, `#/f/…`), which credits the wrong page and, for a guide, shows a stranger nothing:
    - **"Copy link" in the drill-in toolbar** (`.cdxtool--copy`, `[data-cdx-copy]`, beside Add to Goals; shown on collections AND guides, to the owner and to a visiting member). It copies `location.origin + publicPath(kind, key)` — `/c/<slug>/` or `/f/<tmdb_id>/` — never the drill-in's own address. On a guide the chip sits over the stills, so it takes the panel's ground there.
    - **A visitor with no account never opens a drill-in.** `toDetail` checks `ANON` first and sends them to `publicPath(...)`, with `location.replace` when they arrived on a shared hash so the drill-in address does not stay in history. Members are untouched.
    - **The film pop-up's Watch Guide button exists for logged-out visitors too**, marked `data-public` and addressed to `/f/<tmdb_id>/`; a member's is still addressed to their own page (`data-home`). One button either way.
    - Tested in `tests/test_shared_links.py`.
  - **A List's Sources render as their own box** (`.csrc` — numbered, bordered, external-link icons) inside the shared `partials/_collection_films.html`, right after the description's Show-more toggle, gated on `is_list and collection.sources`.
  - **On a phone, the logged-out film table drops its Collections column** (`.coll__films--noyou` at ≤640px): four fixed columns left the title a track about thirty pixels wide, so titles ran under the numbers. The member table is unchanged.
  - **The sitemap lists every collection page** (`ops.seo._collection_entries`) alongside every film page; `/logger/` was dropped from it, since a logged-out request there only redirects.
- **Collection slugs stay globally unique** (`Collection.slug = SlugField(unique=True)`, `catalog/0034`) — the earlier per-Lens-only uniqueness is retired. `Collection.save()` mints the slug globally (via `catalog.models._unique_slug` with no `lens=` scope). The slug is still the addressing key for the drill-in hash, even with no server route at `/c/<slug>/` anymore.
- **Lens pages — NOT built yet.** Intended at `/lens/<lens_slug>/` (lens slug is globally unique). The `/lens/` prefix namespaces them off top-level routes.
- **Slugs are internal plumbing, auto-minted, never hand-edited on `/admin`.** `Lens.save()` / `Collection.save()` derive the slug from the name on create (via `catalog.models._unique_slug` — globally unique for both now), and **never regenerate an existing slug** (it's the collection's drill-in hash address, `#/c/<slug>`, and seeds the collection's mosaic art). The `/admin` (siteadmin) console — the single editorial CRUD for Lenses/Collections — neither shows nor edits slugs (the `LensForm`/`CollectionForm` omit the field and the list views dropped the Slug column). Slugs today power the client-side `#slug` deep-links + mosaic seed; `Lens.slug` is also the stable semantic key the scoring engine branches on (`lens__slug == "movements"/"lists"`). Films have **no** general slug — only `rt_slug`, a Rotten Tomatoes external id for the reviews URL.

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

- **Collection size: aim for ~10–25 films per Collection; the single spine List ("Greatest 250 Films of All Time") is the deliberate large exception at ~250.** This is an editorial target, NOT a schema constraint — `collection_films` imposes no min/max. Do not add a film-count constraint to the DB.
- **The canon holds FEATURE films only — no shorts.** A feature runs
  `catalog.models.FEATURE_MINUTES` (41) or longer; the top bar's search filter
  uses the same constant. Fame is no exception: *Un Chien Andalou*, *La Jetée*,
  *Night and Fog*, *Meshes of the Afternoon* and *The House Is Black* were all
  removed under this rule, and Renoir's 40-minute *A Day in the Country* stays
  out. (That cleanup left the spine, "Greatest 250 Films of All Time", at 245;
  *Beau Travail*, *Yi Yi*, *Sátántangó*, *Chungking Express* and *Parasite*
  were moved up from "Beyond the Greatest 250" to make it 250 again. A film
  cannot be on both: moving one is an add to the spine and a remove from
  Beyond, and is worth the spine premium to anyone who has logged it.)
  - **`Film.runtime`** (`catalog/0048`; minutes, from the same TMDB call as
    everything else in `sync_film`). **NULL means "not known", never "short"**
    — TMDB answers 0 for a film it has no length for, and that never overwrites
    a stored one. `Film.is_short` is true only for a KNOWN running time under
    the line.
  - **The door is `CollectionFilm.save()` on create**, which raises
    `ShortFilmError`. Every membership comes through it — `add_membership`
    (admin, campaigns) and the build's `get_or_create` — so there is no path
    that skips it except `bulk_create`, which is already forbidden for
    memberships (see the orphan rule). A membership that already exists can
    still be saved; the door is only for coming in.
  - **Each way in handles a short before it reaches the door:** the build
    leaves it out and lists it on the summary (`result["shorts"]`, so one short
    cannot fail a 250-film build); the `/admin` membership editor answers 400
    with the reason, and first re-syncs a film whose running time was never
    asked; a campaign is refused when it is made (`tmdb.movie_runtime`) and
    again at enactment.
  - **`check_canon_films` is the audit** (read-only, safe with no arguments):
    `CANON_FILMS` / `CANON_SHORTS` / `CANON_NO_GUIDE` / `CANON_RUNTIME_UNKNOWN`
    lines, the films named, and `--check` failing on a short or a missing
    guide AFTER printing. `/deploy` runs it as an advisory post-deploy step.
    It is also the one place that says whether **every canon film has a Watch
    Guide**, which is a standing promise of the site. An unknown running time
    is reported, never a failure; **`refresh_tmdb --missing-runtime`** fills
    those in for canon films.
  - **Removing a film from the canon is done the way a campaign replacement
    does it, never by hand in the database:** flag `orphaned_via_campaign`
    when the removal leaves it in no collection, THEN call
    `scoring.mutations.remove_membership` — one ledger event per membership,
    a line on every affected member's Scoring Timeline, the badge re-minted,
    and no unflagged orphan left behind. The `/admin` membership editor calls
    the same function but does not set the flag, so a film removed there from
    its last collection shows up in `prune_orphan_films --check`.
- First two Movements to build: **Mumblecore** (loose/contested recent canon — bold brand signal) and **French New Wave** (canonical anchor). Chosen as a deliberate high/low-centrality, settled/contested contrast to stress-test curation + scoring.

## Background jobs & scheduled tasks

- **Jobs are Django management commands.** The same command runs identically in dev (manual / local cron) and prod — logic lives in the app; the scheduler is just a dumb trigger.
- **Prod trigger: Heroku Scheduler** (add-on) runs commands on a schedule (daily / hourly / every-10-min, in **UTC**), each on a one-off dyno. Heroku has no free tier (post-2022), so runs consume dyno hours.
- **Jobs must be idempotent** — Heroku Scheduler is at-most-once-ish with no retries, so re-running (or a skipped run) must be safe.
- **Celery is deferred.** It needs a broker (Redis add-on) + always-on worker dyno(s) — real cost/complexity. Adopt only for genuine *triggered async* work (run-now-off-the-request, retries, fan-out), never for periodic batch jobs. Before Celery, prefer lighter queues (Django-Q2 can use the Postgres DB as its broker — no Redis; or RQ).
- **Current/planned jobs:** **TMDB cache refresh — `refresh_tmdb` management command, BUILT** (re-syncs Films whose `tmdb_synced_at` is older than the cutoff — default 150 days — via `tmdb.sync_film`, keeping cached TMDB data under TMDB's **6-month retention cap**; idempotent; failures are skipped and retried next run; run on Heroku Scheduler daily; it records an `ops.Log` row per run so **scheduled** runs — not just admin **Run**-button runs — surface a *last run* in the `/admin` **Jobs** page, which auto-lists management commands from `siteadmin._JOB_APPS` and shows each job's latest `ops.Log`; `siteadmin.job_run` dedups so a self-logging job isn't double-logged); score recompute on editorial change (starts as a command; graduates to a queue only if it must ripple immediately). (A YouTube-liveness job existed but was removed — collection videos will use a parameterized YouTube search link at UI time, like films.)

## Infra notifications — admin error surfacing (`ops.InfraNotification`)

- **`ops.InfraNotification` is the staff-facing operational-alert feed.** It surfaces actionable infra/operational messages (chiefly **failed background/async jobs**) to admins in the siteadmin console under the **Notifications** node (`/admin/infra/`, `siteadmin:infra_notifications`), with an **unreviewed-count badge** on the nav (via the `/admin`-scoped `ops.context_processors.infra_badge`). It is distinct from `ops.Log` (a passive audit trail): notifications are alerts an admin is meant to see and clear. Each has `level` (error/warning/info), `source` (category key), `title`, `message`, `related_pk` (loose pointer to the originating row — **no cross-app FK**, so `ops` stays uncoupled), and a `status` of **`new` (unreviewed) / `reviewed`** that the admin flips **manually** (there is no auto-review; `reviewed_by`/`reviewed_at` are stamped on toggle).
- **RULE: every background/async job MUST route its failures here.** On failure, push one via **`ops.models.InfraNotification.push(title, message, *, source, related_pk)`** — always **best-effort** (wrap the call so a notification hiccup can never mask the original failure). Do this at the job's failure **choke point**, not scattered across call sites.
- **Pattern (the AI collection pipeline sets it):** `ai.pipeline._notify_infra_failure(orch, message)` is the best-effort wrapper; it's called from **`_fail()`** (the single funnel every technical build error routes through) and from **`reap_stalled_builds()`** (the server-restart/stalled-job path). Deliberately **NOT** notified: an editor's intentional **cancel** (`cancel_build`) and a valid **REJECTED** curation outcome (INSUFFICIENT) — those are expected outcomes, not infra failures.
- **New jobs follow suit.** Any future job — e.g. the planned **campaign-validation** job — must push to `InfraNotification` on failure (its "the model never answered" / errored-orchestration case), reusing this same feed rather than inventing a new surface.
- **Social sign-in errors also route here (`source="oauth"`).** `accounts.adapters.SocialAccountAdapter.on_authentication_error` pushes an `InfraNotification` whenever a Google/Apple sign-in fails *after* the user returns to our OAuth callback — a real technical error (token exchange / state mismatch / provider misconfig) as **Warning**, or a user declining at the provider (`cancelled`/`denied`) as **Info**. This exists so a "clicked Google — didn't finish" analytics state (Visitors funnel) can be diagnosed after the fact. Note the honest limit: *pure abandonment*, where the user never returns to our callback, can't reach this hook and stays invisible. Best-effort (never disturbs the auth flow). Tested in `tests/test_oauth_error_notify.py`.

## AI collection pipeline (`ai` app)

- **What it is:** an admin-triggered agentic builder that creates a Collection + its Films from a prompt — two curators (Claude + GPT) → a synthesizer (Gemini) → validation → TMDB film resolution. Built and wired.
- **Execution:** runs **in-process on Python threads** (`ThreadPoolExecutor` in `ai/pipeline.py`), NOT Celery/broker/worker dyno (consistent with the Celery-deferred stance above). Progress is written to `ai.Orchestration` and polled by the admin; `reap_stalled_builds` marks builds killed by a dyno restart as failed. Works on the single always-on web dyno.
- **A build lives on the web dyno, so any dyno restart kills it mid-run** — a deploy (`git push heroku`) **or** a `heroku config:set`. Never change config or deploy while a build is running. This is enforced at **two** levels: (1) `/deploy`'s Preflight runs `python manage.py active_builds` against prod (reaps stalled zombies first, so only a live build blocks) and **refuses to deploy** while one is active; and (2) a **git `pre-push` hook** (`scripts/pre_push_active_builds.sh`, wired via the pre-commit framework's `pre-push` stage in `.pre-commit-config.yaml`) runs the same check on **any** push to the `heroku` remote — so a raw `git push heroku` that bypasses `/deploy` is still blocked. Install once per checkout with `pre-commit install --hook-type pre-push` (the `/wt` bootstrap does this automatically); override only when certain with `git push --no-verify`. **Never branch on the exit code of a `heroku run` command — it is ALWAYS 0**, even when the remote command raises. The hook trusted it and so silently waved every deploy through, including one that killed a live build. `active_builds` therefore prints a machine-readable **`ACTIVE_BUILDS=<n>`** line on stdout *before* it raises, and callers over `heroku run` must read that instead and **fail closed** when it is absent (the dyno may not have started at all). Any future prod gate run this way needs the same treatment. Tested in `ai/tests.py::TestActiveBuildsGate`.
- **Killing a build:** the build page (`admin/collections/build/<pk>/`) has a **"Kill job"** button (shown only while running) → `ai.pipeline.cancel_build(pk)`, which flips the job to FAILED so the UI stops immediately and the worker unwinds at its next stage boundary (`_bail_if_canceled` / `BuildCanceledError`) — **no collection is ever created after a kill**. Honest limit: a leg already deep in a long model call keeps running until that call returns (it can't be interrupted mid-flight); for an immediate hard-kill of a curation-bound build, restart the web dyno (`heroku ps:restart web -a cinebrats`).
- **The Anthropic curator is the slow/fragile leg for source-heavy Lists.** The `lists_curation` prompt tells the curator to try every named source (web-searching when a URL fails) but to **move on and curate from what it could reach** rather than hard-stopping — earlier wording demanded 100% source access and would return `[[STATUS: INSUFFICIENT]]` (→ REJECTED, no collection) when a source was JS-rendered/truncated/bot-blocked to `web_fetch`. A curator returning INSUFFICIENT surfaces as a **REJECTED** build with the reason; a curation-timeout as **FAILED**.
- **Film resolution is pin-first, then best-match.** TMDB's first search hit is NOT reliable for short/generic titles (real failures: "Salesman" → *Star Spangled Salesman*, "The Class" → *Front of the Class*, "Dreams" → *Field of Dreams*). So each film in the upload/synthesis contract may carry an optional **`tmdb_id`**, which pins the match exactly and skips search; otherwise `ai.pipeline._resolve_film` scores every candidate (`_score_hit`: exact title match, year proximity, penalty for extra words, popularity only as a tiebreak) and takes the best. Anything whose match doesn't clearly correspond to what was asked is flagged **Check** on the build summary (`_is_suspect_match`) so a wrong pick is caught at review. Note `_int_or_none` is a YEAR parser (clamps to 4 chars) — use `_id_or_none` for ids or 27375 silently becomes 2737.
- **Manual List builder (for the spine / large Lists).** The single-pass two-curator flow can't honestly build a 250-film List in one call (the volume forces memory-reconstruction, which the honesty rules forbid — so a good curator refuses). For that, `admin/collections/new` → List has a **"Construct this list manually"** checkbox: it hands back the curation + synthesis prompts as copy-paste blocks (run by hand in a chat LLM, in batches — no single-pass constraint), then you **upload the resulting JSON file** and the app resolves films + creates the collection. Reuses the same `Orchestration` + build-progress/summary UI and the shared `_resolve_and_create()` (also used by the automated `_build`). Prompts `lists_manual_curation` / `lists_manual_synthesis` (seeded by `ai/0013`, **no LLM attached** — run outside the app; `PromptForm` allows LLM-less prompts). Upload JSON is the automated synthesis contract plus a top-level `name`: `{name, short_description, description, films:[{title,year,justification}], sources:[{name,url}]}`.
- **Config lives in the DB, seeded by migration** `ai/0011_seed_pipeline_config` (+ `pipeline_seed.json`): the 3 `LLM` rows (one per platform) and the prompts. Prompts are loaded by **name** at runtime (`<family>_curation` / `<family>_synthesis` for families `movement`/`auteurs`/`lists`, plus `collection_validation`) — no prompt text is hardcoded. Seeding makes the config reproducible and **survives a DB reset** (a wipe previously left prod empty because nothing was seeded).
- **Sized for the spine:** the curation/synthesis timeouts and output-token caps in `ai/pipeline.py` are tuned for the ~250-film spine List (curation up to 20 min, 32k/24k token caps; the reaper auto-tracks at curation + 5 min). Every other collection is ≤25 films and finishes in minutes, well under those ceilings — so the large limits only ever bite for the spine.
- **Secrets:** `LLM.api_key` is Fernet-encrypted at rest (`ai/fields.py`), keyed by **`FIELD_ENCRYPTION_KEY`** — a required Heroku/`.env` config var; any encrypted-field access raises without it. API keys are **entered per-environment in `/admin → LLMs`**, never committed (the seed migration leaves them blank).
- **`TMDB_API_KEY`** (env var) powers the film-resolution stage.

## Substack auteur tooling (`/admin` → Collections → "Substack Post")

Admin-only workflow for drafting a Substack **guide** for an Auteur collection, entered per-collection from the Collections list (a **"Substack Post"** button on each `lens__slug="auteurs"` row → `siteadmin.auteur_sources_detail`, `admin/auteur-sources/<pk>/`). It is **not linked in the admin nav** — the button on the row is the only entry point. Three collapsible steps on one page (`siteadmin/auteur_sources.html`, native `<details>`, all collapsed by default):

- **Step 1 — Find Sources (`ai/auteur_sources.py`).** An async, web-searching LLM run (Anthropic server-side web tools via `call_and_log(web_tools=True)`) that finds **holistic, career-spanning** sources (articles / long interviews / YouTube video essays) about the director — never single-film reviews. Saves each as an `ai.AuteurSource` row (`catalog.Collection` FK, `url`, `title`, `kind`, `origin` ai/manual, `status` candidate/kept/discarded, `summary`; `(collection, url)` unique). Runs on a daemon thread + `Orchestration.Kind.AUTEUR_SOURCES`, polled by the page. Capped at **`_MAX_SOURCES = 5` per run** and **search-first** (curate from result snippets, `web_fetch` sparingly) — the earlier trailer-searching + per-page fetching made runs blow the timeout. Re-running ("Find Additional Sources") **excludes every existing source** (any status, so discarded ones don't resurface) to find genuinely new ones. UI is **one flat list**: discarded rows are struck through in place (Discard/Restore/Delete), plus an inline add-a-source row. **Delete** = permanent DB removal (can resurface later); **Discard** = soft, stays out of results and future runs.
- **Step 2 — Build Article (`ai/auteur_article.py`).** One async LLM call → **`ai.AuteurArticle`** (OneToOne to the collection, `content` = rendered HTML), shown in a **contenteditable box that auto-saves as you type** (debounced AJAX → `auteur_article_save`; no button). Uses **only the kept (non-discarded) sources**. Renders a fixed article skeleton: an `<h1>` title **"A Guide to the Films of <Auteur>"** + a standard subtitle + a `TODO` cold-open, then six sections — **Why Is X Important?**, **What Is X Known For?** (these two kept deliberately non-overlapping — importance/influence vs. recurring signature), **X's Essential Films** (one entry per canon film sorted by an importance `rank`, each with its **own per-film "Worth +N Points on CineBrats"** line under the title — the film's `√membership_count` value from the scoring index (`idx["value"]`), `fmt_points`-formatted, linking to `/canon/#<slug>`; each film = plot/themes description, optional cultural `context`, and a 2–3-sentence critical/cultural `response` summarized from the sources, rendered **unlabeled** — **no trailers, no pull-quotes**), **My Hot Take** (static `TODO`), **Where to Dive Deeper** (bulleted kept-sources list, rendered in code from the DB — the Step 1 finder prompt now *requires* a one-sentence summary per source), and a closing **Epilogue** (static `TODO.` + the standard CineBrats blurb). **Citations everywhere list the author's name only, never the publication.** **Any work's title (film/book/TV/etc.) the model names in prose is bolded** — the model wraps titles in `**markdown bold**` and `_rich()` converts that to `<b>` while escaping everything else (LLM-supplied HTML can't leak through). The seeded **`auteur_article` Prompt** holds only the general voice/quoting rules; per-section instructions + the JSON contract are appended in code, and the LLM only produces the prose/films/questions (title, subtitle, worth-lines, Hot Take, Dive Deeper, Epilogue are code-rendered). Regenerating overwrites (confirm via a Bootstrap modal, not a browser dialog).
- **Step 3 — Move to Substack.** A single **"Copy prompt"** button that copies to the clipboard a Claude-Code-ready prompt **plus the current article HTML** (not part of the AI pipeline) — the user pastes it into a Claude Code chat with the Claude Chrome extension + Substack editor open, and CC recreates the article (sections → Heading 1, film sub-headers → Heading 4, title/subtitle into Substack's fields, a YouTube trailer link CC finds and places under each film header, and the closing "Epilogue" paragraph italicized), and **saves a draft, never publishes**. (Trailers are deliberately CC's job here, not the pipeline's.)

Prompts `auteur_sources` (`ai/0019`) and `auteur_article` (`ai/0021`) are seeded, wired to the Anthropic `LLM`, and registered in `ops/config_manifest.py`. Same background-thread caveat as collection builds: **editing files / any dyno restart mid-run kills the job** (there is no reaper for these kinds yet). Auteur-only for now; List/Movement variants deferred.

## Taste → Collection pairing (`/logger` — the public front door)

- **The taste-pairing flow IS the live Logger** (homepage `/` and `/logger/`): "CineBrats learns your taste in film and pairs you with **Collections** (Movements/Auteurs/Lists) matched to your taste — not individual movies." A guest rates **10 films**, answers **3 questions** (foreign-language / favorite genres / oldest decade), and an LLM picks the canon Collections that fit. **`LoggerView` is the pairing front door** (renders `logger.html` — the old drag-to-rate logger was replaced); the experimental `Logger2View`/`logger2.html` were removed and **`/logger2` 301-redirects to `/logger/`**. Guest flow is entirely **client-side (localStorage) + a stateless endpoint** — no user-data schema changes. The `_first_default_collection()` pool always defaults to the 21st-century list (the old first-visit `lg_seen` cookie/revert is gone).
- **The pairing brain is `ai/pairing.py::pair_collections(ratings, answers, *, limit)`** — a **lightweight, synchronous, single LLM call** (NOT the heavy multi-curator collection *builder*): it feeds the ~75 collections' names+descriptions + the viewer's rated films + answers to the model and parses back `[{name, slug, lens, reason}]`. Reuses the `ai` infra: the editable **`collection_pairing` Prompt** (loaded by name, seeded by `ai/0017`, wired to the **Anthropic** `LLM` row, registered in `ops/config_manifest.py`) + `ai.integrations.call_and_log` (logs to a new `Orchestration.Kind.COLLECTION_PAIRING`, `ai/0016`). Dynamic context (films/answers/catalog/output-contract) is appended in code so editing the prompt body only changes voice. Raises `PairingError` on any failure — the endpoint degrades gracefully, never 500s.
- **Endpoint `POST /logger/pair/`** (`catalog.views.logger_pair`, public, in `PUBLIC_URL_NAMES`): validates ≥10 ratings, bounds prompt size (≤60), and **throttles 6/session/hour** as the LLM-cost backstop (client also gates re-run to +5 new ratings). At 10 films the client opens the pairing modal (3 questions on one screen → spinner → results); results (Collection name + reason) show **3** picks, gate films/swap/full-canon behind login, and persist in localStorage. **Post-login handoff BUILT:** signing in from the results modal imports the guest's ratings/goals + the three taste answers via `guest_import` (`paired`), turns the paired Collections into real `Goal`s, and lands the new member on `/canon`. **AI goal recommendations on `/canon` (BUILT):** the `recommend_goal` endpoint (rate-limited by `last_ai_use_at` + the `ai_uses_per_day` Setting) recommends + sets one fresh Collection goal, server-side-filtering out collections the user has already seen ≥ the `ai_goal_rec_seen_cap` Setting. Tested in `tests/test_logger2.py`.
- **`/logger` has no hero.** The page opens straight onto a **control bar** (`.l2-bar`): the pool controls as labelled columns (label stacked ABOVE its control — side by side the two labels spent a third of the bar's width and truncated the collection name to a stub), hairline rules between the groups, and the mode switch held at the right in a matching labelled column. Both hero variants — the newcomer pitch and the 10+-ratings one — are **deleted**: it is a tool a member uses repeatedly, not a page that pitches at them, and nothing in its header varies by rating count any more. In Single Film mode the SAME bar holds the page title ("Log any film you've seen" + a film-strip mark + a caveat to its RIGHT on the same row, naming the canon and the Cinephilia Score and linking each to its /guide entry) where the pool controls sit in batch mode — one object in both modes rather than an empty frame in one. Batch bottom-aligns its labelled columns; single has no labels (the switch's is hidden there) and centres instead, so the title sits level with the switch. **Three layout rules hold it together, and all three were bugs first:** labels are `white-space:nowrap` (a wrapped "# OF FILMS:" made its column taller and knocked the switch's own label out of line); every column AND the tools wrapper floor at `min-width:min-content` (shrink past that and the labels spilled sideways, then the controls slid under the switch); and the bar is `flex-wrap:wrap` with the tools at `flex:1 1 27rem`, so below ~980px the switch drops to its own line instead of the controls running through it. **The switch's track owns the width** (`width:17rem`, halves at `flex:1 1 50%`, `overflow:hidden`) rather than sizing to its labels, so the knob's 50% and a half can never disagree. Its labels are choreographed to the knob: the leaving one lightens at once, the arriving one waits `.17s` before darkening — cross-fading them on click left the incoming label as dark type on the black track for a quarter-second while the knob was still travelling, which reads (and photographs) as a broken switch. Tested in `tests/test_logger.py::TestLoggerPage`.
- **Single Film mode (`/logger` → **Log a Single Film**) — BUILT.** The batch grid can only offer films the canon already holds, so this is how a member logs anything else: a search field over **all of TMDB**, and picking a result **ingests the film** and opens the standard film modal to rate and date it. Two member-only endpoints in `catalog/views.py`: **`logger_search`** (`GET /logger/search/?q=`, one TMDB call per query — the search payload only, no per-result detail fetches, 12 results, each annotated `seen` from the viewer's own `UserFilm` rows; a TMDB outage degrades to an empty list, never an error) and **`logger_add_film`** (`POST /logger/add/`, `sync_film` create-or-update so a film we already hold **keeps its pk and its ratings**, then returns the modal payload). A TMDB hit with **no release date is filtered out of the search** — `sync_film` refuses to ingest one, so the row could only ever fail when clicked. Logging itself is the ordinary `log_film` endpoint, so **a canon film scores exactly as it does anywhere else** and a non-canon one writes its zero-delta ledger item. Notes: `/logger` hides the modal's own **Log it** button (the batch grid has its own rate-and-save row) — Single Film re-reveals it by adding **`.allow-log`** to `#film-modal` before opening, and a capture-phase handler strips it on any batch tile; the payload→`data-*` mapping now lives once in **`CBFilmModal.openPayload(f)`** (shared modal partial), which `/canon`'s search/random tools also use. **CineBrats Canon is the default and unchanged.** Tested in `tests/test_logger_single.py` — note its `shipped_weights` fixture: a migrated DB still carries the legacy `base_z = 1.0` weights row (`apply_canon_only_weights` is a command, not a migration), under which a non-canon film is worth 1.00, so any test asserting canon-only scoring must drop the weights rows and let `current()` mint the defaults.
- **Single Film mode is not bare before a search — a "New in theatres" row sits under the box.** `GET /logger/new/` (`catalog.views.logger_new_releases`, member-only) returns at most **`_NEW_RELEASES_MAX` (8)** recent popular films from **TMDB Discover** (`catalog.tmdb.discover_recent`: popularity over the last ~75 days with a vote floor — no LLM anywhere near it). The TMDB side is **cached site-wide** under `_NEW_RELEASES_CACHE_KEY` for six hours (ten minutes after an outage, so it is retried rather than blank all day) because the set is the same for every member; only the `seen`/`canon` marks are per-viewer, computed exactly as `logger_search` computes them. A film with no poster or no release date is never offered (no tile, and `sync_film` would refuse it). The row is **ONE row by design** — eight across on desktop, a sideways-scrolling row on a phone — never a wall of suggestions; it hides while a search has results and returns on clear, and a tile is a search hit in poster form that goes through the same `pick()` → `logger_add_film` path. Tested in `tests/test_logger_new_releases.py`. **A second row, "From the canon"** (`GET /logger/canon-sample/`, `logger_canon_sample`), is **`_CANON_SAMPLE_MAX` (8)** random canon films with a poster, **a fresh draw on every page load**, taken locally from `canon_film_ids` with **no TMDB call**; films the member has not logged are preferred, falling back to the whole canon when fewer than a row remain. These films are already ours, so a canon tile opens the modal straight from `film_modal_data` by pk (adding `.allow-log` first, since `/logger` hides the modal's Log it) — no ingest. Same one-row rules and show/hide behaviour as the row above. Tested in `tests/test_logger_canon_sample.py`.
- **`/logger`'s mode control is ONE row of three equal segments (`.l2-seg`, `[data-l2-mode-b]`), spanning the container.** The labels are spelled out in full — **Batch Log Films from CineBrats Canon** / **Batch Edit Films You've Already Seen** / **Log a Single Film** — because the control is the only place the page explains itself. Equal widths on purpose: sizing them to their labels made the longest one look like the main one. Internally the modes are still `batch` / `edit` / `single`, and **one `setMode()` owns what each shows**. The bar is hidden outright in edit mode (**`.l2-bar[hidden]{display:none}`** — see the trap below), and the editor's own head is styled to match it, so the page reads as one panel under the control in every mode.
  - It has been through three shapes now — a two-way switch, then 2+1 tabs, then a job/source two-level control — and all of them are gone along with their CSS (`.l2-mode`, `.l2-modegrp`, `.l2-tabs`, `.l2-src`, `.l2-chip` for the source). The two-level version is the instructive one: nesting the film source under a job switch hid "log a single film" behind a second control, and spelling all three out costs a few words and no clicks. The bar's vertical **perforations between control stubs went too**.
  - **TRAP, and it has bitten three times in this file: a class that sets `display` BEATS a bare `hidden` attribute.** `.l2-bar` (flex), `.l2-src` (flex) and `.l2-more` (now flex) each shipped visible while the JS was setting `.hidden` correctly — the Load more button sat on a filtered list with nothing left to load. **Any element here toggled through the `hidden` attribute needs its own `[hidden]{display:none}` rule**; `tests/test_logger_edit.py::TestTheHiddenAttributeIsNotShadowed` pins the ones that exist.
- **Edit mode (`/logger` → **Batch Edit Films You've Already Seen**) — correcting films you have already logged. BUILT.** A dense editing table where a correction costs ONE gesture and nothing reloads: the rating slider commits on **release** (not on every pixel of the drag), the date through its own picker, and removal takes **two clicks** on the same button (it arms, showing "Remove" for 4s, then commits). The two-step is deliberate — a one-click unlog writes to the database on a misclick, and undoing it would leave an unlog/re-log pair on the member's Scoring Timeline; arming writes nothing. A saved row washes green for a moment rather than growing a badge, which would move the controls as it appeared.
  - **The writes are the ORDINARY endpoints** — `log_film` (a re-rate returns no score event, see `scoring.mutations.log_film`), `set_watch_date` (never a scoring event) and `unlog_film` (which dispatches `cb:film-unlogged`, so the top-bar score rolls down for free). Reusing them is the point: a correction must score exactly as the original action did. The **bulk** endpoint below reuses them too, one film at a time.
  - **The watch date is set through a picker of our own (`.l2-dp`), never a native `<input type="date">`.** Three reasons it had to be: the browser's calendar is a different widget on every machine and drops into a page that looks nothing like it; the field reads as three separate number spinners; and it cannot express **"I don't remember when"**, which on an imported log is the answer for most films. The picker holds both answers plus Today/Yesterday, disables future days, and opens on the film's own month. The row shows one control reading the date or *"Not sure when"* — the undated state is SAID, not left as an empty box.
  - **Every date helper here works in LOCAL time and never touches `Date.parse`/`toISOString`.** `new Date("2026-05-04")` parses as UTC midnight and prints as 3 May anywhere west of Greenwich; `toISOString()` shifts it back the other way. A watch date is a calendar day, not an instant — the same reason the site never localizes one (see the timestamps rule). Use `parseIso`/`toIso` in the logger's edit IIFE.
  - **Every edit confirms itself twice:** the row washes green (a badge would move the controls as it appeared) and a toast says what happened, phrased from the SERVER's answer rather than the value sent. The shared `window.CBLoggerToast(msg, kind)` is the page's one toast, so the two modes cannot leave each other's message on screen.
  - **`GET /logger/logged/` (`catalog.views.logger_logged`) is the list**, the member's own rows only, filtered by `watched` (a year, or `unknown`), `released` (a year) and the rating, paged at `_EDIT_PAGE` (60) with a `has_more`. It is ordered **newest-watched first with the undated LAST** — `F("watch_date").desc(nulls_last=True)`, deliberately NOT `accounts.views._DIARY_ORDER`, because Postgres sorts NULLs first under a plain `-watch_date` and would open the editor on the films that have no date at all. On a Letterboxd-imported log that is nearly all of them (a real account: 1,916 undated of 1,936), which is also why **"No date" is offered as a filter with its own count** rather than being treated as missing data.
  - **`sort` is ONE sort, never a stack** (`_EDIT_SORTS` / `_EDIT_SORT_LABELS`, offered to the client with page 1 so the endpoint is the thing that says which sorts exist): watch date (the default), title, rating, release date. Each ends in a tiebreak that cannot itself tie (the pk) so a page boundary never repeats or drops a row, and each puts its own **missing values last** — the editor should open on the films it can tell you something about. **The title sort runs in PYTHON (`_title_page`), not SQL**, because alphabetical order here is `catalog.sorting.film_sort_key` — a leading article set aside and the title accent-folded, the same rule the canon's own names follow. That rule knows about forty articles across six languages and does not survive translation into a SQL expression, so the choice was one alphabet or two. It reads id + title for the member's own log (a few thousand rows, no join) and pages the sorted ids.
  - **A row's title and poster open the shared film modal**, carrying `data-cf` (the film id) and nothing else — the shared `[data-cf]` handler in `_film_modal_js.html` fetches the payload on first click and hydrates the element into an ordinary trigger. That is why `_logged_rows` stays thin: a list that runs to thousands of rows cannot carry a modal payload per row. (That handler now also activates on Enter/Space, since these triggers are `role="button"` on elements the browser will not key-activate by itself.)
  - **The RATED filter is a MIN and a MAX (`rmin`/`rmax`), not a band name** — `rated=none` for the films logged without one. The bands are only the *stops* the control offers, so a different set of stops needs no change to the endpoint; the bounds come from `accounts.bands` (see the scoring section) and are shipped to the client with page 1, because these are the same bands the profile groups a member's films by and one definition is the only thing keeping the two surfaces honest. The button prints the band's NAME and the menu prints its range — the full label truncates in a control sized to sit beside two year pickers. "Not rated" is offered with its count only when the member has any, exactly as "No date" is.
  - **A typed range is the same control's other answer** — the RATED menu ends in a **Custom range** row (`.lg-dd__cust`, two fields reading high-first like a band's printed range, plus Apply) under a hairline below the four stops. It needed **no endpoint change at all**: `rmin`/`rmax` were always a pair of bounds and the server never learns a band's name, so a typed pair produces the same `"min:max"` value a band does and `query()` is untouched. A band boundary is not where every member's idea of "the good ones" falls. Rules it keeps: an **empty end is its own natural bound** (1.00 / 0.00), not a missing answer, so "0.60 and up" is sayable; a pair **typed backwards is still that range** (it applies and rewrites the fields tidy, rather than refusing something whose meaning is plain); a non-numeric or out-of-0–1 value marks its own field and filters nothing; and **choosing a band afterwards empties the boxes**, since numbers left standing would name a filter that is not in force. It rides on `picker()`'s optional fourth argument (`foot` — html + `wire`), so the two year pickers and the sort are untouched; the panel must **`stopPropagation` on its own clicks** or `picker()`'s document-level close handler shuts the menu the moment a field takes focus.
  - The year lists and the band list come back with **page 1 only** and describe the **whole log, not the filtered slice** — otherwise choosing a year would erase every other year from the control that did the narrowing. The client builds the two pickers **once** for the same reason (and because rebuilding re-attaches their outside-click listener to the document).
  - **The row's "In canon" chip carries the tooltip that gives it a size** (`canon_tip`, built server-side by `catalog.views._canon_tip`): *"Belongs to 4 collections in the CineBrats canon. Worth 1.12 points."* The chip itself states a fact with no magnitude — a film in one collection and a film in nine wear the same mark — and the two numbers come from `get_canon_index()`'s `centrality` and `value`. It is built on the server because a points figure has exactly one format (`fmt_points`) and a count has another (`commas`); the page only escapes it into `data-tip`. The shared `[data-tip]` pill makes its trigger focusable, so the chip carries a `:focus-visible` ring — and no cursor change, per the tooltip rules.
  - **Edit mode multi-selects — `POST /logger/bulk/` (`catalog.views.logger_bulk`).** Every row carries a checkbox (always present, never behind a "select films" toggle: a column that comes and goes shifts every row sideways at the moment you reach for it), a sticky `.l2-selbar` appears while a selection exists, and `.l2-bulk` applies ONE set of corrections to the lot — rating, watch date, add to one or more Tracks, unlog — each **opt-in**, any combination, and never written until a **summary step** has said in sentences what is about to happen. Unlog is deliberately exclusive with rating and date (there would be nothing left to hold them) but **not** with Tracks: "this doesn't belong in my log, but keep it in the list" is a real intention. Each option is its checkbox and nothing else — the paragraph that explained what unlogging does was removed, per the standing rule against help text in a UI that was not asked for one. Notes:
    - **What it means for the ledger** — the question this file demanded be answered before any bulk write existed. It means nothing new: every film goes through the ordinary `scoring.mutations` calls one at a time, and there is no batched score event. Every film here is already logged, so a bulk re-rate writes no event at all (`log_film` returns `[]` for a re-rate), a watch date never was an event, and an unlog is — forty unlogs put forty rows on the Scoring Timeline, which is right, because forty separate things happened to the score and one "bulk edit" row would hide which films they were. Tracks never touch scoring (different table).
    - **It is chunked, and the endpoint enforces that** (`_BULK_MAX` = 100 films per request; the client slices at 50 and accumulates). Each film is its own transaction with its own canon lock, so one request carrying a whole selection would sit past the dyno's 30-second ceiling and die having said nothing.
    - A key **absent** from the JSON body means "leave this alone" (`_NO_CHANGE`), which is how an empty watch date — "I don't remember when", the real and common answer on an imported log — stays tellable from one that was never sent. Ids that are not the member's own rows are **dropped, not refused**: the page they came from may simply be stale.
    - The track list comes from **`GET /logger/tracks/`** (`logger_tracks`); `tracks.views.tracks_for_film` answers the same question for ONE film and a selection has no single answer to that. A track's cap is a fact about the track, so once `services.add_film` raises `TrackError` that track is skipped for the rest of the selection and reported once.
    - Selection lives **only in the DOM** — a row that leaves the list takes its tick with it, so the endpoint is only ever told about films the member can currently see.
  - **Both lists on the page share ONE Load more — `.l2-more`** (the batch grid's and the editor's), and both say **how many remain** rather than only that more exist: a member cannot see the pool, only the screenful of it, and "a few more" and "a thousand more" are different decisions. The grid's count comes from `logger_films`' `remaining` (and `pool_remaining` on the first paint, which for a guest cannot know about the films they rated in localStorage); the editor's is `total` minus what it has rendered. **`.l2-more` needs its own `[hidden]{display:none}`** — see the trap below.
  - **`.l2-more` holds TWO answers in one frame — "Load more · N remaining" and "Show all"** (`.l2-more__b` / `.l2-more__all`, divided by a hairline). They are the same question at two sizes, so they are one control rather than two, and Show all hides itself when a single batch is all that is left — a second answer identical to the first is not a choice. Both lists honour **`?all=1`**: `logger_films` lifts its per-request `n` ceiling for it (that ceiling exists to stop a stray `n=99999`, not to overrule a member who said "all"), and `logger_logged` drops its page size (`_title_page` takes the size as an argument). The editor renders **`var PAGE = {{ edit_page }}`** from `_EDIT_PAGE` for the same reason `SHOW_N` is rendered from `pool_size`: a page that disagreed with the endpoint would hide Show all a batch early or leave it offering nothing new. Measured on a real 1,935-row log: 412KB in ~50ms.
  - **The batch grid has NO "Cycle · Get N new films" button either.** It dealt a fresh hand at random, which made it the one control on the page that could lose your place: the screenful you were part-way through was simply gone. With Load more and Show all under the grid, the pool is walked through rather than re-shuffled. `loadBatch()` stays — a filter change still swaps the whole batch, and still resets the session-shown set, since films excluded for being on screen under the last collection are perfectly new under this one.
  - **The batch grid has NO "# of films" control.** It showed one of 10/25/50/75/100 and made the member answer a question about pagination before they could log anything. It now shows `LoggerView.POOL` (25) and offers Load more, like the editor. `var SHOW_N` is rendered from `pool_size`, so the page and the script cannot disagree about the batch size — if they did, Load more would hide itself on a full first batch or never hide at all.
  - **All three modes hang the same distance below the mode control** (`.l2-bar`'s margin and `.l2-edit`'s are one measurement; single mode sits under the bar, not under the control) and their panels share its left and right edges. Each mode used to set its own gap, which made switching modes look like the page shifted under you.
  - The pane **ships empty and fills itself** on first open: the list is the page's one unbounded query and most visits never touch the tab. Tested in `tests/test_logger_edit.py`.
  - **Trap:** `.l2-filter .lg-dd{flex:0 1 17rem}` is a WIDTH written for the bar, but `.l2-filter` is a flex **column**, so that basis lands on the HEIGHT. Every older use happens to override it; a new dropdown inside a `.l2-filter` must state its own or render ~272px tall.
- **Both AI recommenders exclude the broad best-of-all-time Lists.** `ai/pairing.py::_EXCLUDED_REC_SLUGS` (the spine `the-greatest-films-of-all-time`, `beyond-250-…`, `greatest-films-of-the-21st-century-so-far`) is filtered from the candidate pool in **both** `pair_collections` (any caller's pool) and `recommend_goal_for_user` — too generic to be a taste-matched pairing or a fresh goal. They're neither shown to the model nor resolvable from a hallucinated name (`_parse_picks` resolves only against the filtered pool). Add a slug there to exclude a Collection from all AI recommendations.
- **Never recommend an Auteur collection for a director the viewer has already rated** (`ai/pairing.py::_run` + `_norm_person`): rating a director's film means they've likely seen that body of work, so its "Essential <Director>" set would be a stale, mostly-complete pairing. Matched by collection name vs the rated films' `director` (accent/hyphen/case-insensitive), guarded so it never empties the pool; applies to `pair_collections` + the goal recommender (both route through `_run`). Tested in `tests/test_logger2.py`.
- **The `/logger` results modal is `pair_collections_rich`-driven** (`{headline, summary, picks}`): a single-column editorial header (headline "You like *…* films." with one asterisk-wrapped phrase styled, over a **second-person** taste summary with film titles bolded), then three collection cards — each a **click-to-reveal blurred veil** over an eyebrow · serif title · 2nd-person reason · a connected top-right chip cluster (Lens · Points · Taste-match %) · a **DON'T LIKE** chip that fades in a reserve pick (6 fetched / 3 shown / 3 reserve; once spent it locks to a "sign up for more" tooltip) · a full-bleed clickable filmstrip (opens the shared film modal, stacked at `z-index:300`, to log). Below: a two-row outro (prose + Google/Apple/email sign-in + Terms & Privacy). Dismissible (X / backdrop / Escape); reopening via the progress bar restores the saved results with **no new LLM call**. Dev toggle `settings.PAIRING_MOCK` (env `CB_PAIR_MOCK`, DEBUG-only) returns canned picks for free UI iteration.

## Community campaigns (`campaigns` app)

Member-driven requests to change a **Collection's film membership** — ADD / REMOVE / REPLACE a film. The **full spec is `docs/campaigns-plan.md`**; the operative points:

- **Lifecycle:** `create → [add/replace] VALIDATING → (AI accept) VOTING → (threshold vote) PASSED → (bg thread) ENACTED`; `reject → VALIDATION_REJECTED`; `deadline & under-threshold → EXPIRED`; `WITHDRAWN`. **Active** = `{validating,voting,passed}`; the other four are terminal. Threshold + window come from `ops.Setting` `campaign_votes_required` (10) / `campaign_voting_window_days` (90), **snapshotted** onto the campaign when voting opens.
- **Limits (UI + DB):** both per-user and per-collection caps are **configurable `ops.Setting`s enforced app-side** (row-locked count checks in the create view — no DB constraint, since a partial-unique can only ever express exactly 1): **M active campaigns per user across all collections** (`campaign_max_active_per_user`, **default 1**, via `_max_active_per_user()`; the create view row-locks the **user** row so concurrent creates on different collections can't both slip through) and **N active per collection** (`campaign_max_active_per_collection`, **default 3**, via `_max_active_per_collection()`; row-locks the **collection**). Both editable in `/admin` Settings, not hardcoded (`campaigns/0009` seeds N, `campaigns/0010` drops the old `one_active_campaign_per_user` partial-unique and seeds M). Also **no duplicate-target** (partial-unique `one_active_remove_per_film` / `one_active_add_per_film` — a fixed 1, kept as a DB constraint). The duplicate-target guard means no `SUPERSEDED` state is needed; enact is idempotent for the rare admin-edit collision.
- **AI validation** (add/replace only): `campaigns/validation.py` runs the seeded **`campaign_validation`** prompt on a daemon thread (`ai.Orchestration.Kind.CAMPAIGN_VALIDATION`), parsing `[[DECISION: ACCEPTED|REJECTED]]`. Accept opens voting; reject terminates; a **job failure keeps it VALIDATING** + pushes to `ops.InfraNotification` + is retried by **`reap_stalled_campaign_validations`** (the collection-build reaper filters `COLLECTION_BUILD` and won't touch these). Remove campaigns skip validation → open voting immediately.
- **Voting** is on **`/c/<slug>/`** (the collection page's Campaigns box): for-only, one vote per campaign, unvote allowed while VOTING, voter list shows **who** voted. The threshold-crossing vote row-locks the campaign, flips `PASSED`, and spawns enactment via `transaction.on_commit`. Terminal campaigns live in a "Past campaigns" modal.
- **Panel shows VOTING + PASSED** (`campaign_panel_context`; the `campaign_sig` includes status so a transition triggers the client's auto-refresh). A **PASSED** campaign renders **in place** as an "implementing" card (row flag `implementing`, `.camp--implementing`) — center column swaps to a "reached its votes; being implemented now" message, voting column shows "✓ Ratified" — and stays until enactment flips it to ENACTED (terminal), at which point it drops from the panel. On the deciding vote, `/campaigns/vote/` returns `ratified:true` → the voter's page fires `CBFireworks.burst` anchored on the card. When the panel poll sees a PASSED card gone (enacted), the client **fades + collapses** it (cards below slide up), swaps the renumbered panel (freeing the per-collection slot → "Start a campaign" re-activates), and re-renders the **films region** in place via **`catalog:collection_films`** (`/c/<slug>/films/`, JSON of `partials/_collection_films.html`, built from the shared `catalog.views.collection_films_context`) — so the added/removed film appears above with no page reload.
- **Community campaigns directory** — `/community/` shows a **site-wide "Campaigns" box** (above Editorial Voting) listing every active (VOTING + PASSED) campaign across all collections, each row linking to its `/c/<slug>/#campaigns-panel`. Built from `campaigns.views.campaign_directory_rows()` (no per-viewer state — pure listing), passed into the `accounts.views.community` context. **Sort (Expiration / Lens) + pagination (5/page) are client-side** off the already-rendered rows (mirroring the `/canon` browse aids): each `.camprow` carries `data-deadline`/`data-lens`, and the inline JS reorders the DOM + slices pages via a `‹ Prev · Page X of Y · Next ›` pager. Add a new metadata column by extending the row dict + `.camprow` template; it stays DOM-driven (no new endpoint).
- **Enactment** (`campaigns.services.enact`, idempotent + row-locked): add/replace resolves the film via `sync_film` (same PK on re-add → ratings preserved) and `add_membership` + decorates the `CollectionFilm` (`added_via_campaign` + `_ref`); remove/replace flags the film `orphaned_via_campaign` **before** `remove_membership` so the fan-out shows the full drop on Timelines. **Never deletes films** (see the "no orphans" rule above). Runs in a background thread; `enact_passed_campaigns` is the safety-net cron; failures → `InfraNotification`, stays PASSED.
- **Notifications** = per-user `CampaignNotification` (validation_accepted/rejected → proposer; approved → proposer + all voters; expired → proposer). Delivered as **sticky, must-dismiss toasts** (`partials/_campaign_toasts.html`, polled site-wide from `base.html`, acked via `/campaigns/notifications/<pk>/ack/`).
- **Jobs (Heroku Scheduler):** `expire_campaigns` (daily), `enact_passed_campaigns`, `reap_stalled_campaign_validations`.
- **Admin:** the siteadmin **Community** section — Campaigns (monitor/enact/withdraw/expire) + Campaign Reasons (the seeded justification catalog). `Campaign.collection` is `CASCADE` (a deleted collection's campaigns go with it).
- **Reminders (not built):** expose who cast each editorial vote on Community; `/settings` panels for a user's campaign votes + editorial votes; a proposer "My Campaigns" list; an admin action to clear an unflagged-orphan alert.

## Editorial voting (`editorial` app) — monthly Polls

Members vote (on `/community`, the `#editorial` panel) for candidate collections to be added; each month is a **round**.
- **Model:** `Nomination` is a **reusable candidate** (Lens type + name + blurb) with **no status** — it's votable iff it's on the current round. `Poll` is the **monthly umbrella**: `month` (unique first-of-UTC-month `DateField`), `status` OPEN/CLOSED, and a **M2M `nominations`** (a nomination can be re-run across many months → one-to-many). **Exactly one Poll is OPEN** (`Poll.current()` = the live round; opening one closes the others). `Poll.results()` = the top-voted nomination per Lens **scoped to that poll**. `Vote` carries a `poll` FK; uniqueness is **`(user, type, poll)`** ("one vote per Lens type per round"); `month_start` (= `poll.month`) is kept only for the tracking-feed hooks. Panel order + the shown Lenses come from `editorial.models.PANEL_LENS_SLUGS`.
- **Voting** (`editorial/views.py` `cast_vote`/`revoke`) is scoped to `Poll.current()`: a vote is rejected if there's no open poll or the nomination isn't on its ballot; the create is wrapped in a savepoint so a duplicate-vote `IntegrityError` doesn't poison the request txn. `voting_panel()` (`editorial/services.py`) builds the live sections from the open poll + the closed polls' winners for the modal.
- **Admin:** all inside the **Nominations** node (no new nav node) — a "Monthly Polls" table (create/edit a poll: pick a month [any day snaps to the 1st], status, and check which nominations are on the ballot; open/close toggle enforces the single-open rule; results page; delete) alongside the by-Lens nominations list.
- **`/community` "View Past Results"** — a trigger in `.ev__head` (shown when closed polls have winners) opening a modal that **reuses the `.cmodal` UX of the `/c/<slug>` "View past campaigns" modal** (styles ported into `community.html`; toggled via the `hidden` attribute; lives in `_voting_panel.html` so it re-renders on every vote swap), listing each past month's per-Lens winners + counts.
- **Migration:** the old free-standing votes (keyed by `month_start`) were wrapped into Polls by `editorial/0005`–`0007` (add Poll+`Vote.poll` → backfill a Poll per vote-month, attach voted nominations, set `Vote.poll` → drop `Nomination.status`, swap the unique constraint). Backfill is a no-op on an empty DB (no poll until an admin creates one). Regression-tested in `tests/test_migrations.py::PollBackfillMigrationTest`.

## Tracks (`tracks` app) — member-made film lists

The user-facing answer to Letterboxd lists: a member groups films under a title +
description. Models, services, admin and feed hooks, plus the member-facing JSON
CRUD in `tracks/views.py` (`tracks/urls.py`, app namespace `tracks`) behind the
Tracks tab; `/t/<slug>/` is still the intended public route and is not built.
`/logger`'s bulk editor adds films through `services.add_film` like every other
caller, reading the member's track list from `catalog.views.logger_tracks`.

- **`Track`** — `user` · `title` · `description` · globally-unique auto-minted `slug`
  (via `catalog.models._unique_slug`, never regenerated — it's the permalink) ·
  **`is_ranked`** · `is_public` · timestamps. **`TrackFilm`** — `track` · `film` ·
  `position` · optional `note` · `added_at`, unique on `(track, film)`.
- **Films need NOT be in the canon** — any film qualifies. One that isn't in the DB
  yet is created via `catalog.tmdb.sync_film`, the same path campaign enactment
  uses, so a film keeps ONE stable PK however it arrived.
- **`film` is `PROTECT`, never CASCADE** — films are never deleted, and this makes
  that structural rather than a convention.
- **Tracks can never move a score.** Scoring reads `collection_films`; `track_films`
  is a different table. That's structural, not a rule to remember.
- **A Track never raises the orphan alert** — that alert is only for a film that lost a collection it once had (see the integrity-check rule in the scoring section above).
  in the scoring section above. Without this, the `/deploy` canon gate would fire
  on every deploy once members add non-canon films.
- **`tracks/services.py` is the single write path** (`create_track`, `add_film`,
  `remove_film`, `reorder`, `delete_track`) — caps, TMDB resolution and feed emits
  live there, not in views. Caps are `ops.Setting`s enforced app-side under a row
  lock (never DB constraints): **`tracks_max_per_user`** (20) and
  **`track_max_films`** (250), seeded by `tracks/0002`, registered in
  `ops/config_manifest.py`.
- **Feed:** `tracks/tracking.py` emits `track_created` (keyed, so idempotent, and
  dropped when the track is deleted) and registers a "Your Tracks" group.

## Shareable expert badges (`catalog.badge` + `Collection.badge_svg`)

A member earns a **badge** by completing a Collection (seeing every film in it).
Badges are complete standalone SVGs designed to be downloaded or posted, styled as
a Swiss/Blue-Note album plate: a flat colour field, a masthead chip, the name set
large, and the film list at the foot.

- **Stored on the row** (`Collection.badge_svg`, `catalog/0041`) so an editor can
  hand-tune one in `/admin` — it is never regenerated on read. Colour is one of
  **eight** plates picked deterministically from the slug, so a badge never
  changes colour. **Every plate inks its type in the one rich black
  `badge.PLATE_INK`** — the inks used to be a deeper shade of each plate's own
  field, which read as faded on the darker stocks.
- **The film list sizes itself to the plate.** `MAX_FILMS` is the ceiling (25),
  but `badge._film_body` measures the space actually left between the certificate
  line and the foot rule — a three-line collection name or unusually long titles
  leave room for fewer — and summarizes whatever it dropped as "AND N MORE". Its
  geometry mirrors `_plate`'s; change one and change the other. The foot prints
  `FILMS N` and the profile URL on a **single row** under the rule
  (`foot_right_same_line=True`). Covered by `tests/test_badge_plate.py`, which
  asserts the list never collides with the foot.
- **A design change is not live until the art is re-minted.** The stored SVG is
  never regenerated on read, so after touching anything in `catalog/badge.py` run
  **`python manage.py mint_badges --all`** — locally AND on prod (`heroku run …`)
  as a post-deploy step. Without it the old art keeps serving.
- **The badge prints the film list, so it must be re-minted whenever membership
  changes.** `catalog.badge.mint(collection)` is the single entry point, called
  from `Collection.save` (on create), from **`scoring.mutations.add_membership` /
  `remove_membership`** (campaign enactment and admin edits), from
  **`scoring.mutations.sync_collection_created`**, and from the **`mint_badges`**
  management command (`--all` re-mints everything after a design change).
  **The AI pipeline does NOT go through `add_membership`** — this note used to
  claim it did. It writes `CollectionFilm` rows directly and then calls
  `sync_collection_created` for the canon bump, ledger event and score fan-out,
  so that is where its re-mint has to live. Without it every AI-built collection
  kept the art `Collection.save` minted at create time, when it had no films:
  "FILMS 0" and an empty list. Tested in `tests/test_badge_plate.py`.
  Re-mint failures are logged, never fatal — badge art must not break a scoring write.
- **`mint_badges --check` is the audit** (`catalog.badge.stale()`, read-only): it
  lists every collection whose stored plate does not say what its films are,
  compared on the plate's TEXT so a hand-tuned drawing is not reported, prints a
  machine-readable **`STALE_BADGES=<n>`** line and exits non-zero on any. Three
  live plates (Aronofsky, Baumbach, Lanthimos) read "FILMS 0" because their art
  was minted at create and never refreshed. Two holes were closed with it:
  `badge.render` draws MISSING art from the collection's real films (it used to
  call `generate_badge(collection)` with no titles), and the build's
  `ai.pipeline._record_collection_created` mints the art even when the scoring
  sync it swallows has failed.
- **The member's name is per-viewer, not per-collection**, so the stored art keeps a
  `{MEMBER}` placeholder that `badge.render(collection, name)` substitutes.
- **`generate_summary_badge`** builds the one "my whole record" plate — generated on
  demand (not stored, since it's per-member), on its own charcoal stock so it reads
  as the summary of the set rather than one more collection plate.
- Rendered on `/home-preview` → **Badges** tab (a section per Lens, always all
  three); the client rasterises the inline SVG to PNG via canvas for download/share.

## Watch Guides (`catalog.WatchGuide` + `ai/watch_guide.py`)

One page per CANON film, telling a reader why to watch it and what to know
first. It is a drill-in on the member page's Canon tab, addressed by hash:
**`/<slug>/#/f/<tmdb_id>`** (the sibling of a collection's `#/c/<slug>`), fetched
from **`GET /f/<tmdb_id>/fragment/`** (`catalog.views.watch_guide_fragment`,
member-only for now; 404 for a film outside the canon). The film modal's
**Watch Guide** pill links to it. **The public, indexable version of the page is
NOT built yet** — that is the point of the feature (search traffic) and the next
piece of work.

- **Every canon film also has a PUBLIC page: `/f/<tmdb_id>/`**
  (`catalog.views.watch_guide_page` → `watch_guide_page.html`), open to anyone
  and written to be found by a search. It is Part 1 of the search-pages work
  (design: the "CineBrats Search Pages" artifact); collection pages at
  `/c/<slug>/` and the rebuilt `/canon/` hub are the parts still to come.
  - **One body, two frames.** The page includes the SAME
    `partials/_watch_guide_body.html` the drill-in fetches, with
    `public_page=True`. That flag changes exactly three things: a deck line
    under the title, **The Case open by default** (a visitor from a search
    gets the answer on screen), and the **AI Watch Companion shown locked** —
    the robot links to `#join` and carries none of the companion's data. The
    fragment never sets the flag, so the member's copy cannot pick these up
    (`tests/test_film_page.py::TestWhatStaysForMembers`).
  - **A signed-in member is redirected to the film in their OWN drill-in**
    (`/<slug>/#/f/<id>`), so the signed-in experience never changes and a
    public link shared with a member still opens the right guide.
    `?public=1` shows a member the page as a stranger gets it.
  - **What a search engine reads** comes from `_watch_guide_seo`: the title
    "`<Title> (<Year>): Why Watch It and What to Know First`", a description
    naming the director(s), the page's own address as canonical, and JSON-LD
    (a `Movie` and a `BreadcrumbList`) made script-safe by `_ld_json`. Change
    the wording there, not in the template.
  - **`partials/_join_box.html` is the one invitation to join on a public
    page** — heading, a line, **Find out** → the homepage wizard, and a quiet
    "Already a member? Sign in". Logged-out only, `id="join"`.
  - **`partials/_watch_guide_fit_js.html` holds what the guide's body needs
    from its host page** (`CBStillFailed`, `CBFitGuideFacts`) and is included
    by BOTH the member page and the public page; the member page's `fitFacts`
    is a one-line call into it. Add host-page behaviour for the guide there.
  - The route is in `PUBLIC_URL_NAMES` and exempt from the returning-member
    redirect; the fragment stays members-only. **The sitemap lists every canon
    film page**, dated by when its guide last changed (`ops.seo._film_entries`).
  - The shared top bar is NOT changed for these pages: it is the homepage's
    top bar too, and the homepage stays as it is.
- **Three sections, each a collapsed `<details>` card under a black band**
  (`partials/_watch_guide_body.html`): **The Case** (why it earns your time, no
  spoilers), **The Briefing** (the context it assumes you have, no spoilers) and
  **The Debrief** (after you have seen it). The first two are WRITTEN — five
  points each, a short bold claim and a sentence or two behind it. **The Debrief
  carries no writing of ours**: it is five links out (YouTube, Rotten Tomatoes,
  Substack, Reddit, Criterion), each a search for this film on that site, built
  by `_watch_guide_debrief_links`. Section titles, subtitles and spoiler flags
  live in `catalog.views._WATCH_GUIDE_SECTIONS`.
- **The guide's styles travel WITH the fragment** (`partials/_watch_guide_css.html`,
  included by the body partial), not in the host page. The guide is fetched
  fresh while the page around it may have been open for an hour; styles kept in
  the host page dressed new markup in old CSS and the first list of points
  arrived as a bare `<ol>`. Keep new guide styles in that partial.
- **The written part is `catalog.WatchGuide`** (`catalog/0045`): OneToOne to
  `Film` (PROTECT — films are never deleted), `case` and `briefing` as JSON
  lists of `{"lead", "text"}`, plain text, plus `written_by`. **One per FILM,
  not per membership** — a film in five collections is written about once.
  `WatchGuide.points(section)` is the reader the page uses; it skips anything
  malformed because the JSON is hand-editable. Stored text is plain and the
  template autoescapes it — never mark it safe.
- **Writing is one model call per film — `ai/watch_guide.py`.** The seeded,
  editable **`watch_guide` Prompt** (`ai/0024`, wired to the Google `LLM` row,
  the model that already closes the build; registered in
  `ops/config_manifest.py`) holds the voice and rules; the film and the JSON
  contract are appended in code, so editing the prompt cannot break the shape
  the page needs. `parse_reply` stores a guide WHOLE OR NOT AT ALL: exactly five
  points in each section, each a short claim plus its support, or `GuideError`.
  The model is told to decline (`{"error": ...}`) rather than guess at a film it
  does not know.
  - **What goes to the model about a film is its title, its year and the names
    of the collections it is in — nothing else.** No overview, no director, no
    credits: that is TMDB's descriptive data and stays out (see the TMDB rule).
    `tests/test_watch_guide_writing.py::TestThePromptSent` pins it.
  - **The model marks what is worth looking up.** In a point's `text` it wraps
    a name or term in double square brackets — `[[Giuseppe Garibaldi]]` — and
    the page turns each into a link to a **Wikipedia search** for those words
    (`catalog/templatetags/watch_guide.py`: `wiki_links` for the text,
    `wiki_plain` for the bold claim, which never carries a link). A search, not
    an article address, so a slightly-off name still lands somewhere. The
    brackets are stored as written, so an editor can add or remove them by hand;
    half-open brackets are dropped, and every piece is escaped. The marking rule
    is part of the output contract in code, not the editable prompt. The model
    is told to write the name as it reads in the sentence, never with a
    Wikipedia label like "(1995 film)", because the bracketed words are also
    what the reader sees.
  - **A film that has a guide is never written again** unless forced, so a film
    arriving in another collection costs nothing and an interrupted run loses
    nothing.
- **Two callers, one path (`write_many`).**
  - **The collection build writes guides as its last step** (`"guides"`, in both
    `STEPS` and `MANUAL_STEPS`, so the automated build, the manual List upload
    and `import_manual_list` all get it). `_resolve_and_create` now saves the
    collection link and result FIRST, then runs `_write_watch_guides`, then
    marks the run COMPLETED — so a run that dies in the stage still points at
    the collection it made. **Nothing in the stage can fail the build**: a film
    that fails is counted in `result["guides"]`, alerted to
    `ops.InfraNotification` (`source="watch_guide"`) and left for the backfill.
    It calls `_set_step` per film, which is also what keeps `updated_at` moving
    so the stall reaper sees a 250-film batch as alive. **A kill stops the films
    not yet started but does not raise** — the collection exists by then, so the
    run finishes COMPLETED and says how many were not started.
  - **`write_watch_guides` backfills the canon.** **With no flags it only
    COUNTS** (`GUIDES_MISSING=<n>`) — the `/admin` Jobs page runs commands with
    no arguments inside a web request, and that must never be a long paid batch.
    `--write` does the work; `--limit N`, `--workers N`, `--film <tmdb_id>`
    (repeatable) narrow it; `--force` rewrites and REQUIRES `--film`, so a canon
    of edited guides cannot be overwritten by accident. It prints
    `GUIDES_WRITTEN` / `GUIDES_FAILED` / `GUIDES_MISSING` lines (read those over
    `heroku run`, never the exit code), records an `ops.Log` row per writing run
    and alerts on failures. Run it on a one-off dyno, never from the web dyno.
- **Once a build's collection exists, nothing may say it does not.** The guides
  stage keeps the run non-terminal for minutes after the collection is live, so
  the three places that used to assume "non-terminal means nothing was saved"
  now look at `orch.collection_id`: **`reap_stalled_builds`** finishes such a
  run as COMPLETED with a guides note (and a `watch_guide` warning) instead of
  FAILED "Nothing was saved"; **`cancel_build`** stores
  `_GUIDES_STOPPED_MESSAGE`, not "no collection is created"; and the build
  page's FAILED branch links the collection and drops "Try again". The failure
  each prevents is an editor rebuilding a collection that already exists, which
  would double every film's membership count.
- **A film the model declines is looked up, then remembered.** A decline
  (`{"error": ...}` → `GuideDeclinedError`) is tried ONCE more with web search on —
  `build_prompt(..., research=True)` appends the `_RESEARCH` note and the call
  goes out with `web_tools=True`. The note adds a way to find things out and
  nothing more about the film (title, year and collections, as before), and
  **bars themoviedb.org as a source**, so the TMDB rule holds for what the
  model reads as well as what we send. A guide written that way is labelled
  `written_by="… , with web search"`. Only a decline triggers the search — a
  malformed reply or a failed call says nothing about the film.
  - **Declined again, the film is set aside: `catalog.WatchGuideDecline`**
    (`catalog/0047`; OneToOne to `Film`, PROTECT, the model's `reason`,
    `declined_at`). `watch_guide.films_to_write` — what BOTH batch callers now
    use — leaves it out for `DECLINE_DAYS` (90), so a run does not pay to be
    declined again and the alert fires once, not on every run. After that it
    is tried again (a newer model may know a recent film). Writing the guide
    deletes the row; deleting the row in Django admin has it tried next run;
    **`--film <tmdb_id>` tries a film whatever is remembered.**
  - **`GUIDES_MISSING` still counts every canon film with no guide**, set-aside
    ones included; **`GUIDES_DECLINED=<n>`** says how many of those are set
    aside. A run with nothing but set-aside films left writes nothing and
    says so.
  - **`ai.integrations._call_google` used to accept `web_tools` and ignore it**
    — a caller asking for web search got a plain call and no sign of it. It
    now passes Google Search as a tool. **Google does not always say what it
    searched for**: a short prose reply came back with its queries, but every
    researched guide (a JSON reply) came back with no search metadata at all,
    though the search plainly ran — the replies knew what the model had just
    said it did not. So the logged reply lists the queries when Google gives
    them and otherwise carries one line saying search was on
    (`_GOOGLE_NO_QUERIES`). Google bills each search query (free up to a
    monthly allowance, then per thousand).
- **A batch gives up on an outage, not on a film.** `write_guide` raises
  `GuideCallError` when the model cannot be reached; `_MAX_CALL_FAILURES_IN_A_ROW`
  (6) of those running stops the batch (`gave_up`), the rest returned as
  `stopped`. A film the model declines or answers badly is about that film and
  never counts. **An interrupt cancels the queue**: `write_many` sets the stop
  flag and cancels unstarted futures on any exception from the calling thread,
  and the command turns SIGTERM (how a one-off dyno is stopped) into an
  interrupt, so nothing queued is still sent — and paid for — after a stop.
- **A non-forced write is insert-only (`get_or_create`).** The call can take
  minutes; a guide that appeared meanwhile (another run, an editor) stands.
- **`/admin` → Exchanges copes with a backfill's run**, which holds two log legs
  per film: the list totals tokens without loading bodies, and the detail page
  shows the latest `_EXCHANGE_LEGS_SHOWN` (200) legs and says how many exist.
- **A row of four stills sits under the description — or no row at all.**
  `Film.backdrops` (`catalog/0046`) holds the TMDB paths of the film's best
  TEXT-FREE backdrops, best first (`catalog.tmdb.pick_backdrops`: no language
  set, near 16:9, wide enough, ranked by TMDB's own ratings, eight kept).
  **NULL means "never asked", `[]` means TMDB has none** — the difference is how
  the backfill finds its work. `Film.backdrop_row` is exactly `BACKDROP_ROW` (4)
  URLs or `[]`: a film that cannot fill the row shows none, because three
  images and a gap reads as broken. The other kept paths are `backdrop_spares`,
  carried on the row for `window.CBStillFailed` (host page) to swap in when TMDB
  no longer serves an image; with no spare left the row removes itself. Stored
  paths are matched against `_TMDB_IMAGE_PATH` before use — the JSON is
  hand-editable and the value becomes an image URL.
  - **Backdrops arrive on the SAME TMDB call as everything else**: `sync_film`
    appends `images` with `include_image_language=null`. `sync_film` is the one
    ingestion path, so the collection build, campaigns, Tracks, the logger and
    the scheduled refresh all fill them with no code of their own.
  - **`sync_film` only overwrites what TMDB/Wikidata actually answered.** A
    reply with no `images` block leaves `backdrops` alone, and
    `wikidata.rotten_tomatoes_slug` is three-valued — the slug, `""` for
    "definitely none", **`None` for "the lookup failed"** — so a throttled
    Wikidata call no longer blanks a film's Reviews link. (It used to return
    `""` for both, which a thousand back-to-back re-syncs would have exposed.)
  - **Existing films: `refresh_tmdb --missing-backdrops`** re-syncs canon films
    whose backdrops were never asked for; **`--film <tmdb_id>`** re-syncs named
    films we already hold (it never ingests — a mistyped id is reported, not
    created) and prints how many backdrops each kept. In the backfill `--limit`
    caps films FILLED, not films tried, so one that keeps failing cannot stall
    the run behind it. The two modes cannot be combined.
  - Tested in `tests/test_backdrops.py`.
- **The AI Watch Companion — a robot on the guide's toolbar (`accounts/companion.py`).**
  It opens a modal that hands the member a ready-written prompt about the film
  ("I'm watching X right now… ask as I watch… no spoilers past where I am…
  say so if you don't know… keep it concise") and a button that opens it in
  **the member's own AI tool, in a new tab**. **CineBrats calls no model here**
  — it writes a prompt and builds a link.
  - **Two stored preferences on `User`** (`accounts/0056`): `ai_companion_tool`
    (blank until chosen) and `ai_companion_note`, a standing note about the
    member that every prompt carries (`clean_note`, capped at `NOTE_MAX`).
    Set in the modal the first time, or any time in **/settings → AI Watch
    Companion**; both go through `accounts.views._save_ai_companion`, so they
    cannot disagree about what is valid. The modal saves via
    `POST /settings/ai-companion/` (`ai_companion_save`). **The settings card
    has no form or Save button of its own** — like every card on that page its
    fields ride on the profile form (`form="profile-form"`, named
    `ai_companion_*`) and are written by the page's one Save button through
    `_save_ai_companion_section`. A blank tool is a real answer ("ask me
    again"), so the card submits an `ai_companion_submitted` sentinel and a
    POST without it leaves the section alone.
  - **`companion.TOOLS` is the one list of assistants** (Claude, ChatGPT,
    Gemini, Le Chat, Grok) and how each takes a prompt in its link. **Gemini
    takes none** (`prefill=None`): there the page copies the prompt and opens
    Gemini for the member to paste. Checked signed-out on 18 Nov 2026: Grok
    shows the prompt; ChatGPT, Claude and Le Chat only act on theirs once
    signed in. **So the page ALWAYS copies the prompt as well as opening the
    link** — re-check the formats if a site changes, but the paste fallback
    means a changed format degrades instead of breaking.
  - **A member can use a tool that is not on the list** — tool `custom` plus
    `User.ai_companion_custom_url` (`accounts/0057`). The prompt goes where the
    address says `{prompt}`; an address without it is simply opened and the
    member pastes. **The address becomes a link the page opens, so
    `companion.clean_custom_url` allows only a plain http(s) address** (http is
    for a tool someone runs on their own machine) — never `javascript:` or
    `data:` — and the page checks the scheme again before `window.open`.
  - **Website or desktop app — `User.ai_companion_open_in`** (`accounts/0058`;
    blank = website, `"app"` = the desktop app). A tool's `app` entry in
    `companion.TOOLS` is the link that opens its DESKTOP APP with the prompt in
    its box, or `None`. **Only Claude has one** (`claude://claude.ai/new?q=`,
    documented by its maker for macOS/Windows/Linux; the prompt is filled in,
    not sent). On 18 Nov 2026 ChatGPT's desktop app registered no scheme of its
    own and Gemini, Le Chat and Grok published none — **do not add an `app`
    link on a guess**: one that opens an app WITHOUT the prompt is worse than
    the website. The "Open it in" control (the /settings card and the modal's
    setup step) is shown only for a tool in `companion.APP_TOOL_KEYS`, and
    `clean_open_in` stores `"app"` only for such a tool, so the choice cannot
    outlive a tool that could honour it. A save that sends no `open_in` (a page
    opened before the choice existed) leaves the stored answer alone.
  - **A page cannot ask whether an app is installed, so the modal tries and
    watches** (`tryApp` in `home_page.html`): the app link goes into a hidden
    iframe (a top-level navigation to an unknown scheme replaces the page with
    an error in some browsers), and if the window never loses focus within
    `APP_WAIT` (2s) nothing answered, so the website is opened instead. A
    blocked pop-up becomes a visible "Open its website instead" link, and the
    success message carries "Use its website instead" too — the guess can be
    wrong in either direction (a cold-starting app can be slower than the
    wait), so both outcomes keep a way to the other. **Never test this by
    opening a real `claude://` link from a browser on a machine running the
    desktop app** — point the tool's `app` at a dummy scheme instead.
  - **Phones are not that setting's business.** The app link is never tried on
    a handheld (`HANDHELD`); there the phone itself hands an ordinary web link
    to an installed app, and to the browser when there is none. That only
    happens for a link the member taps, so **the launch control is a real
    `<a target="_blank" rel="noopener">` whose `href` follows the prompt**
    (`syncHref`), not a script-opened window — which also means no pop-up
    blocker can stop the website path.
  - **`/settings#section` JUMPS, never glides** (`openFromHash` uses
    `behavior: 'instant'`). An animated `scrollIntoView` started while the page
    was still arriving left the section's controls dead until a reload — it
    was reported on this card's tool dropdown, arrived at from the modal's
    link, and was never reproduced under automation.
  - **The prompt's wording lives in `prompt_parts`** (head / the words that
    introduce the note / tail). The page joins the parts itself, so the prompt
    follows the note with no round trip; `compose()` is the same join for
    tests. It names the film by title and year only. The member can edit the
    prompt in the modal; edits apply to that launch and are never stored.
  - **The robot button carries the film's name as `data-film-title`, never
    `data-film`.** `data-film` is the shared film modal's trigger, and using it
    opened that modal underneath the companion.
  - The modal's markup and script are in `home_page.html` (members only); the
    button, with everything the modal needs as `data-*`, is in the fragment.
  - Tested in `tests/test_ai_companion.py`.
- **`write_many(workers=1)` runs inline on the caller's thread and connection**;
  more than one uses a thread pool whose workers each open and close their own
  connection. Tests set `watch_guide.DEFAULT_WORKERS = 1`, because a pool thread
  cannot see a test's uncommitted rows.
- **`ai.integrations._call_google` now enforces its `timeout`** (the SDK takes
  milliseconds). It did not before, so a stalled call never returned — fatal for
  a batch of per-film calls. `max_tokens` is still NOT applied on that platform:
  its output limit also counts the model's reasoning, so a cap sized for the
  reply can cut the reply off.
- **A guide call may take ten minutes (`watch_guide._TIMEOUT = 600`).** The limit
  is there to catch a stalled call, not a slow one. At 180 seconds
  `gemini-4-carbon` was cut off on about one film in six (`504
  DEADLINE_EXCEEDED`), each of which was paid for and tried again — and a
  timeout counts toward the six-in-a-row give-up, so a slow model could stop a
  batch that had no outage. **Google's daily request limit is per MODEL and set
  by the project's usage tier**, not by the spend cap: the first full backfill
  stopped at 250 requests a day on `gemini-3.1-pro-preview`. Check
  aistudio.google.com/rate-limit before a large batch.
- **The facts row is ONE row** (release year, director, collections, points,
  trailer, AI Watch Companion — the viewer's own rating was removed to make
  room). `fitFacts()` in the host page measures it after every mount, resize and
  font load: if the cells would wrap, the director's cell (`data-wg-director`)
  is hidden (`.is-tight`), and if that is not enough the cells close up
  (`.is-snug`). A phone is too narrow for one row whatever is dropped and wraps
  there, as every facts row on the site does.
- **The facts row's collections count names its collections** on hover, focus
  or tap: the itemized tooltip (`.tip-rich`), in name order, on a trigger
  (`.wgtip`) that takes the member page's light metric underline (`.metric__v`:
  1px dotted, darker on hover) in place of the tooltip's heavier default. **On a
  phone the box hangs from the facts panel, not from the number** — anchored to
  the number it ran off the right edge of the screen as soon as a collection's
  name was long. Tested in `tests/test_watch_guide.py::TestTheMetricsRow`.
- **The page chrome around the guide:** the red "way back" bar for BOTH drill-ins
  on the member page is now a toast in the bottom-left corner (`.cdx-backbar`,
  outside the drill-in because a fixed element inside a transformed one rides
  with it), stacked with the other toasts by the stacker in `base.html`, which
  also lifts the stack above the footer rail while that toast is showing. The
  Canon tab's note swaps to a Watch Guide wording while a guide is open. The
  collection page's Analysis cell and the guide's Trailer cell are an icon only.
- Tested in `tests/test_watch_guide.py` (the page) and
  `tests/test_watch_guide_writing.py` (the call, the build stage, the command).

## Tracking feed (`tracking` app) — "Things You're Tracking"

A **generic, DRY** per-user activity feed shown on `/settings`. One reframe underpins it: a **subscription** (a durable follow *edge*) and an **event** (a point-in-time fact) are different things — the feed stores *events*; follow *edges* come in Phase 2.

- **RULE — track user-facing actions BY DEFAULT.** Whenever you build (or touch) a feature where a user *does something they'd plausibly want to look back on later* — creating/voting/submitting/completing/earning/joining/etc. — **emit a `TrackerEvent` at that action's choke point.** This is the expected default, not an optional extra; a new user-facing action that produces no feed entry should be a deliberate, justified exception. The natural cue: **if an action already fires a `CampaignNotification` / user-facing "something happened," it should `emit` a tracker event on the same line** ("notify" and "track" travel together). Cost is ~one line, so there's no reason to skip it.
- **The extension recipe (do this, in order):** (1) add a `source` value to `TrackerEvent.Source`; (2) in the *owning* app's `tracking.py` (create the file if absent, import it from that app's `apps.py` `ready()`), write a tiny `on_<event>(...)` helper that calls `TrackerEvent.emit(user, source, message, url, subject=("<type>", id), key="<stable-unique-key>")` — use a `key` for singular facts so it's idempotent + `drop`-able on reversal; (3) call that helper from the action's view/service/job; (4) put the `source` into a tracking **group** via `tracking.registry.register_group(label, icon=..., sources=(...))` (add it to an existing group, or make a new group — that's the collapsible sub-box it appears in); (5) if pre-existing rows should appear, add a one-shot idempotent **backfill** migration in `tracking/`. That's the whole checklist — **no new table, no new settings-page UI** (icons, timestamps, the collapsible sub-boxes are all generic). Model new work on `campaigns/tracking.py` (full example: lifecycle emits + two groups) or `editorial/tracking.py` (minimal: one emit + one group).
- **Model + one DRY push API.** **`tracking.TrackerEvent`** — an append-only, materialized feed row: `user · source · created_at · message · url · subject_type/subject_id · key · read_at` (`read_at` present but unused; unread/badges are a pure add later). **`TrackerEvent.emit(user, source, message, url, *, subject=None, key=None)`** is the single push path — best-effort (a feed hiccup never breaks the triggering action; no caller try/except needed), mirrors `ops.InfraNotification.push`. `user` accepts an instance or pk. A non-blank `key` makes the write **idempotent** (partial-unique on `(user, key)`), so lifecycle hooks can fire repeatedly; `TrackerEvent.drop(user, key)` removes a keyed event when the fact no longer holds (un-vote / un-follow).
- **Organized by group, not a flat feed.** `tracking/registry.py` holds an ordered list of **groups**, each `{key, label, icon, sources:[…]}` (`key` = `slugify(label)`, its stable id for pagination), registered via `register_group`. `groups_for(user)` returns each group with its first page of `events`, a total `count` (header badge), and `num_pages`/`page_range`; `group_page(user, key, page)` yields any page. **Paginated at `PER_PAGE=10`** per group — each sub-box has a **‹ Prev · Page X of Y · Next ›** pager that *swaps* (replaces, not appends) the box's list to the chosen page, fetched from **`accounts:tracking_group_feed`** (`/settings/tracking/<key>/?page=N` → JSON `{html, has_more}`). The `/settings` "Things You're Tracking" card renders **one collapsible sub-box per group** (collapsed by default), each simply listing that group's activity. Current groups: **Your Campaigns** (`campaign_created`, `campaign_result` = your own), **Campaigns You've Voted On** (`campaign_voted`, `campaign_vote_result` = a voter's copy of a passed campaign), **Your Editorial Votes** (`editorial_vote`). Note the `campaign_result` vs `campaign_vote_result` split exists *precisely* so a passed campaign lands in the proposer's group for the proposer and the voter's group for each voter.
- **Decoupling:** subjects are **loose `(subject_type, subject_id)` refs, never a cross-app FK** — so `tracking` imports nothing from `campaigns`/`catalog`/`editorial`; those apps depend on it (same rule as `ops.InfraNotification.related_pk`). Each owning app keeps its emit hooks + `register_group` calls in its own `tracking.py`, imported at **app-ready** (`campaigns/apps.py`, `editorial/apps.py` `ready()`). Wiring lives at the same lifecycle choke points that fire `CampaignNotification` (create · vote/unvote · validation accept/reject · enact · expire) and the editorial vote/revoke views — `CampaignNotification` (interruptive sticky toasts) and `TrackerEvent` (passive feed) are complementary, fed from the same hook.
- **Message wording is safe HTML.** A feed `message` is **built with `django.utils.html.format_html`** — **film & collection titles are wrapped in `<b>`** and every dynamic part (title, month) is escaped at build time — so it stores pre-escaped HTML and the template renders it with `{{ e.message|safe }}`. New emit helpers MUST follow this (use `format_html("… {} …", _b(title), …)`, never a raw f-string with `<b>`), or titles won't bold / dynamic text won't be safe. Keep messages short (the model caps `message` at 300 chars). Say the **specific month & year** (`month_start.strftime("%B %Y")`), never "this month".
- **Rendering:** shared partials `partials/_tracker_events.html` (the event rows for a group / a "Load more" page, given `tracker_events`) + `partials/_tracker_icon.html` (a `source/group → icon` map, also on `TrackerEvent.icon`). Timestamps use the `<time data-localtime>` convention; the per-sub-box "Load more" JS calls `CBLocalize()` on the appended rows.
- **Phase 2 (not built):** "follow a user" / "follow a collection" become a `Subscription` edge model + more `source`s/groups + a followed-subject fan-out (loop followers, `emit` to each). Everything above is designed so this is pure addition.
- **Backfill:** `tracking/0002_backfill_existing` seeds the feed from existing campaigns/votes/editorial votes via the real `*.tracking` helpers (idempotent via keyed emits; a no-op on a fresh DB); `tracking/0003` reclassifies existing voter results to `campaign_vote_result`.

## Outbound webhooks (`webhooks` app) — film-log integrations

Per-user outbound webhooks: when a member logs a **new** film, CineBrats POSTs a generic JSON payload to each URL they've configured — so they can wire film logs into Zapier / Make / n8n / anything that accepts an HTTP webhook (IFTTT-specific `value1/2/3` flattening was **deliberately skipped**; the generic JSON works with IFTTT's raw-JSON ingredient if ever needed).

- **OFF by default for everyone.** `accounts.User.webhooks_enabled` (BooleanField, **default False**, `accounts/0035`) is a master switch enforced **inside `webhooks.delivery.fire_film_logged`** — it no-ops unless the switch is on, *independent of* whether any `Webhook` rows exist. So there are two gates: the master switch **and** per-URL enable/disable (plus "no URL configured = nothing fires"). Toggle it on `/settings` (the **Integrations** card, `form=webhooks_enabled`).
- **Model `webhooks.Webhook`** (user, url, enabled, auto-minted `secret`, created_at, + lightweight status: `last_status`/`last_error`/`last_delivered_at`/`failure_count`). `MAX_PER_USER = 5` (app-level cap in the add view). A webhook **auto-disables after `AUTO_DISABLE_AFTER = 15`** consecutive failures; re-enabling clears the streak.
- **Fire point:** the `log_film` view (`catalog/views.py`), gated on `created` — only a genuinely NEW log fires (not a re-rate), and **not** `guest_import` (no burst of historical pings). Delivery is **best-effort, fire-and-forget** (a daemon thread via `_dispatch`); a slow/dead endpoint never blocks or breaks the log response. Consistent with the Celery-deferred stance; a dyno restart mid-send can drop a ping (acceptable).
- **Payload** (`build_payload`): `{event, logged_at (UTC iso), user:{profile_slug, cinephilia_score}, film:{tmdb_id,title,year,director,rating}, collections:[{name,slug}]}` — **no email** (identity rule); the score is computed at send time (so a film-logged ping reflects the score *after* the new film). Headers: `X-CineBrats-Signature: sha256=<HMAC of body, keyed by the webhook secret>`, `X-CineBrats-Event`, and **`X-CineBrats-Delivery: <uuid hex>`** (unique per POST, for receiver-side idempotency). Signing lives in the shared `_send(webhook, payload) → (ok, status, err)` core (no DB writes); `deliver` wraps it to record status.
- **"Send test" button** (`/settings` Integrations card → `webhook_test` view → `delivery.send_test`): POSTs a one-off `event:"test_ping"` payload (sample film) so a receiver can be verified end-to-end without logging a real film. **AJAX — no page reload** (`webhook_test` returns JSON for XHR, redirect+flash as a no-JS fallback); the result shows as a toast and the Integrations box stays open. A test **never** records status or touches the failure streak. The **signing secret is not displayed** on `/settings` — a prominent "Copy secret" button copies it from a `data-secret` attribute.
- **SSRF hardening (`is_safe_url`):** https-only (http allowed only when DEBUG), hosts resolving to private/loopback/link-local/reserved/metadata IPs are blocked, and redirects are refused (`_NoRedirect`). The `urllib` open is S310/B310-ignored the same way as `catalog/tmdb.py` / `siteadmin/umami.py` (pyproject + `.qlty`). Residual DNS-rebinding risk is noted in the code.
- **A user's dead endpoint is NOT an admin `InfraNotification`** — that feed is for CineBrats' own jobs; a failing user URL surfaces only in their `/settings` status + auto-disables. Settings CRUD lives in `webhooks/views.py` (`webhook_add`/`_delete`/`_toggle`, owner-scoped). Tested in `webhooks/tests.py`.

## Conventions established so far

- **A member's username (`profile_slug`) is auto-minted but member-editable.** It
  is still derived from the email local-part at sign-up (`base_profile_slug`,
  unique suffix, never re-derived), and nothing asks for it during onboarding —
  but the **/settings → CineBrats Profile → "My username"** field now lets a
  member change it. **`accounts.models.validate_profile_slug(raw, *, user=None) →
  (slug, error)`** is the single rule (slugify + 3–30 chars + `RESERVED_SLUGS` +
  uniqueness, excluding the member's own row) and is used by BOTH the live check
  endpoint **`/settings/username-check/`** (`accounts.views.username_check`, JSON)
  and the `form=profile` save path — the client blocks the submit on a known-bad
  username, the server re-validates and, on a conflict, keeps the old username and
  flashes why instead of silently rewriting it. The field echoes the NORMALIZED
  slug back ("Jon Powers!" → jon-powers) so the member sees the address they will
  get, and warns that changing it breaks already-shared links. Tested in
  `tests/test_profile_username.py`.

- **There is no `/home/` route.** `MemberHomeView` / `member_home.html` rendered a
  signed-in page with an empty content block; it was unlinked and is deleted. A
  member's home IS their own page at `/<profile_slug>/` (`accounts.views.member_page`),
  which `/profile/` redirects to.

- **Campaigns + editorial voting are HIDDEN behind `settings.SHOW_COMMUNITY_FEATURES`
  (default off).** Both features stay fully built — models, endpoints, background
  jobs, `/admin` console and the tracking hooks all still run and still record
  events; only the front-end surfaces are gated: the `/community` Campaigns
  directory + Editorial Voting panel, the site-wide `_campaign_toasts.html` poll,
  and the "Your Campaigns" / "Campaigns You've Voted On" / "Your Editorial Votes"
  boxes on `/settings` (a tracking group declares `feature="community"` in its
  `register_group` call and the template skips it). The per-collection campaigns
  panel was already behind the separate `show_campaigns` template flag. The flag
  reaches templates as **`show_community_features`** via
  `catalog.context_processors.feature_flags`; set the `SHOW_COMMUNITY_FEATURES`
  env var to `1` to expose the whole feature again — no data migration. When you
  add a surface for either feature, gate it the same way. Tested in
  `tests/test_empty_states.py::TestCommunityFeatureFlag`.

- **Every member-only section that can be empty MUST have an empty state, and it
  must drive the member somewhere.** A brand-new account is the first impression
  of the product, so a section with no data says what goes there and links to
  where it is made — never a blank panel, and never a dead-end line. The single
  component is **`partials/_empty_state.html`** (`.cb-empty` styles live in
  `base.html`, so any page can just include it): pass `text=` (a statement) or
  `task=` (the "Task:" phrasing, used where the nudge IS the instruction), plus
  up to two `action_url`/`action_label` pairs. Gate every one on `is_owner` — the
  nudges are the owner's chores; a visitor gets the plain line. Rules learned
  building these: keep the About Me box to ONE task line (it is a fixed slab —
  stacking one nudge per blank field overflows it); a **tracking group** carries
  its own empty copy via `register_group(..., empty=, empty_url=, empty_label=)`
  rather than repeating one generic line down the card; and a summary artifact
  that would certify nothing (the master badge plate at zero collections) is not
  rendered at all. Also gate **share controls on there being something to share**
  (`films_count`). Covered by `tests/test_empty_states.py` — add a case there
  whenever you add a section that can be empty.

- **A /settings section that rewrites its rows wholesale MUST submit a sentinel.**
  Taste answers, My Top Ten and Moments each delete-and-recreate on save, deriving
  "the member emptied this" from "no fields arrived" — so a POST to the profile
  form that didn't carry the section would silently destroy saved data (a bare
  `form=profile` bio save wiped all three). Each section now renders a hidden
  `taste_submitted` / `top_ten_submitted` / `moments_submitted` field and its save
  path no-ops via **`accounts.views._section_submitted`** unless that sentinel is
  present; clearing on purpose still works because the blank fields and the
  sentinel arrive together. **Any new wholesale-replace section must do the same.**
  Regression tests: `tests/test_settings_sections.py`.

- **The Taste tab is editable IN PLACE by its owner — the pencils on `/<slug>/#taste`.**
  Each Taste answer card carries a hover pencil (`.tcard__edit`, always visible
  at ≤640px since a phone has no hover), and the Top 10 and Moments boxes each
  carry one beside their ⓘ (`.box-edit`). Each opens a modal on the page's
  `.tkmodal` shell and saves through its own member-only endpoint —
  `taste_answer_set` (`POST /settings/taste/answer/`, changes ONE answer and
  keeps its position; choosing WHICH questions to answer stays on `/settings`,
  where the rows-of-six rule lives), `top_ten_save` (`POST /settings/top-ten/`)
  and `moments_save` (`POST /settings/moments/`). **The two list endpoints take
  exactly the `/settings` form's fields and share its validation** through
  `accounts.views._parse_top_ten` / `_parse_moments` (all-or-nothing Top Ten,
  YouTube-link + title rules, the `MAX_MOMENTS` cap), so the modal and the
  settings page cannot disagree about what is valid; a refusal comes back as
  the same sentence the settings page flashes, shown inside the modal. **Each
  answers with server-rendered HTML the page swaps in** — the three partials
  `partials/_taste_card.html`, `_home_top_ten.html` and `_home_moments.html`
  are what `home_page.html` renders too, so the swapped-in markup is what a
  fresh load would show (the Moments partial covers both the grid and the
  owner's empty state, so adding the first or removing the last Moment swaps
  between them). The modal's own controls are the `/settings` pickers restated
  under a `te-` prefix because the page already owns `.moment` for the video
  cards. The film-modal `[data-cf-tmdb]` trigger and the Moment play button are
  document-delegated, so they keep working on swapped markup; the pencil
  handler is delegated for the same reason. **The Top 10 modal is
  drag-sortable** (a grip per row, the Tracks list's pointer mechanics minus
  the table: the lifted row follows the pointer while a spacer holds its
  place; arrow keys on a focused grip move a row too) and **rank is a row's
  position**: `renumber()` rewrites the number, the labels, the posted
  `fav_<n>` name and the menu's open direction from DOM order after every
  move, so nothing is posted until Save. The Moments modal shows each clip as
  a watch URL (the store keeps only the id) with a live thumbnail, labelled
  fields, and an Add control at the top that inserts the new row FIRST. Tested
  in `tests/test_taste_edit.py`.
- **A Moment is a YouTube clip and a title — nothing else.** The note that used to
  sit under a Moment's title (`Moment.description`) is gone: field, column
  (`accounts/0055`), both editors and the card. **The title defaults to the
  video's own title on YouTube**: `GET /settings/moments/youtube-title/?v=<link>`
  (`accounts.views.moment_youtube_title` → `accounts.youtube.video_title`, the
  public oEmbed endpoint — no API key, cached a week per id, best-effort so an
  outage just leaves the field for the member to type in). Both editors (the
  `/settings` rows and the member page's Moments modal) fetch it on URL input
  and write it only into an EMPTY title or over one they filled themselves
  (`data-auto`), never over anything the member typed; a saved Moment opens with
  its stored title. The network chokepoint for tests is `accounts.youtube._get`.
  Tested in `tests/test_taste_edit.py::TestAMomentIsNamedByYouTube`.
- **The "Things You're Tracking" card on `/settings` is hidden behind
  `settings.SHOW_TRACKING_FEED` (default off)**, exactly as campaigns are behind
  `SHOW_COMMUNITY_FEATURES`: the feed keeps recording every `TrackerEvent`, the
  per-group page endpoint stays built, and the view skips `groups_for` while the
  card is off. Reaches templates as `show_tracking_feed`. Set the env var to `1`
  to show it again. Tested in `tests/test_empty_states.py` + `tracking/tests.py`.
- **A guest can import Letterboxd BEFORE having an account — `accounts.PendingLetterboxdImport`** (`accounts/0051`). `/onboarding` step 3 posts the export to the public **`onboarding_letterboxd_stash`** endpoint (size-capped like the `/settings` upload + 10/IP/hour via cache), which **parses it immediately** (`parse_export`/`parse_lists`) and stores the result as one JSON `payload` (`serialize_parsed`) plus the chosen `rating_map` — **the zip itself is never kept**. The browser holds only the opaque `token` (in the wizard's localStorage `state.lbPending`). At sign-up the client flush passes `lb_token` and **`apply_guest_import` claims it** via `accounts.letterboxd.claim_pending` — row-locked, single-use, idempotent (a repeat claim by the same user returns the same run; another user or an unknown token gets `None`) — which starts **the same `run_import`** the `/settings` upload uses, fed by `parsed=` instead of `zip_bytes`. `guest_import` returns `lb_import_id` so the wizard opens the usual progress modal and polls. `purge_pending_letterboxd_imports` (Heroku Scheduler, daily; idempotent) sweeps unclaimed rows after 14 days and spent ones after 1. Tested in `tests/test_letterboxd_pending.py`. The magic-link path carries `lb_token` in its `guest_payload` too (the wizard's email option posts it), so a sign-up that finishes in another browser still claims the parked export. The wizard is four steps — Taste, Top Ten, Letterboxd, Sign up (Google / Apple / email) — and after the post-signup flush it sends the member to their homepage.
- **The Activity diary's period index folds OLDER years under their decade, and a big period gets a one-row A–Z strip.** `accounts.views._log_index(groups)` turns `_home_log`'s flat groups into the sidebar's entries: **every year is ONE group — the current year included** (`_log_group_key_label` no longer splits the current year into months; the group endpoint still parses a month key so an old link works) — the **current decade's years stand alone**; every older year nests under a decade header ("2010s", with the decade's total; **every decade starts folded** — the client unfolds only the one holding the selected period; headers fold and unfold, they never select). **Every index row is set in ONE typeface, with no glyphs and no captions** — a faint hairline (`.log2__sep`) parts the runs (current-decade years · folded decades · undated), the decade header carries a chevron, and its years indent beneath it; per-row icons and run captions were both tried and removed. **Each dated period has a two-way order switch at the far end of its header** (`.log2__sort`): **Newest** (reverse-chronological by WATCH date, the default, same-day ties keeping the server's log-date order) or **A–Z**; Unknown Watch Date has no chronology and is always A–Z with no switch. A period with **24+ rows** (`MIN_FOR_TOOLS` in the "section view" script in `home_page.html`) **in A–Z order shows the `.lg2tb` strip**: all 27 letters on ONE row, each a flexible cell at a fixed position, absent letters dimmed rather than dropped, each live one scrolling to its first row. That is the whole toolbar — the sort/filter controls it briefly had were removed as too many options, and **there is deliberately NO search box.** A smaller period, or one in Newest order, shows no strip. It runs **client-side over the rows the section already holds**: the view reorders the `tr.log__row` rows in the table and renumbers `data-idx`, so the generic CAP/"show more" machinery pages them unchanged; rows carry `data-watched` (the ISO watch date). Tested in `tests/test_activity_index.py`.
- **The Activity diary's order needs all three of `-watch_date, -log_date, -id`** (`accounts.views._DIARY_ORDER`). Watch date is the chronology, but most films share one — everything logged in a sitting lands on today — and sorting on it ALONE leaves same-day order to the query plan, so a film just logged surfaced anywhere inside its own day. `log_date` (insert-only, "when they told us") is the real tiebreak; the pk settles a shared `log_date` (a Letterboxd import writes a whole day in one transaction). The first paint and the on-demand group fetch MUST use the same order or paging a group repeats or drops rows.
- **A Letterboxd export carries NO ranked/unranked flag** — every list CSV emits sequential `Position` values from 1 whether or not the list is a ranking, and the metadata header is only `Date,Name,Tags,URL,Description`. So an imported list becomes an **unranked** Track (`is_ranked=False`); the order still comes across in `TrackFilm.position`, so a member whose list really was ranked just ticks "Ranked order" and the numbering is already right. Don't try to infer it from the title.
- **A logged film carries TWO dates, and they answer different questions.**
  **`UserFilm.log_date`** (was `created_at`) is when the member TOLD US — insert-only,
  and the moment the score moved, so the **Scoring Timeline** (which reads the
  ledger's own `ScoreEventItem.created_at`) and a Collection's **completion date**
  both key off it. **`UserFilm.watch_date`** (a nullable `DateField`, `accounts/0052`)
  is the day they ACTUALLY SAW IT: any day in the past, editable forever, and the
  thing the **Activity diary** orders and groups by. **`backdated` is gone** — a
  backdated film is simply one with `watch_date IS NULL` ("seen, but I don't
  remember when"); those still score and still complete Collections, they just have
  no place in a chronology, so they collect under "A Long Time Ago, Before Records
  Were Kept", alphabetically. Rules:
  - **Every write path sets it.** `scoring.mutations.log_film(..., watch_date=...)`
    defaults to **today** via a `_TODAY` sentinel (distinct from an explicit `None`,
    which means unknown) and only applies it on CREATE, so a re-rate never moves it.
  - **The film modal is the only UI that asks** — one quiet "Watched today · change"
    line (`.watchd`) offering a date or "I don't remember". For a film already
    logged it saves immediately via **`/films/<id>/watch-date/`**
    (`catalog.views.set_watch_date`); for a new log it rides along with the log POST.
    Changing it is **NOT a scoring event** (no ledger write, no score change).
  - **`/logger` never asks** — batch logging assumes today; correct it in the modal.
  - **Letterboxd:** the diary date becomes `watch_date`; a row with no diary date
    imports with `watch_date=None` rather than pretending it was watched today.
    `log_date` is always the moment the import ran — an import IS a logging event.
  - The modal fetches the stored date from `/film/<id>/data/` when its log panel
    opens (only a logged film has one), rather than every tile carrying it — and
    note `data-watch` on a tile is the STREAMING url, not a date.
  - Explained to members in the Guide (`ops/0080_faq_watch_date`). Tested in
    `tests/test_watch_date.py`.

- **User presence — `accounts.User.last_seen_at` + `ops.LastSeenMiddleware`.** The middleware (last in `MIDDLEWARE`, after auth) stamps `last_seen_at` on each authenticated request, **throttled to ≤1 write/user/60s** (a single cheap `UPDATE`, no save signals, best-effort). The `/admin` **Users** list uses it for an **"online now"** indicator (green dot + badge for anyone seen within `ONLINE_WINDOW_MINUTES = 5`, in `siteadmin.views`) plus a **Last seen** column — distinct from `last_login` (sign-in time only). Note: site-wide background polling (e.g. campaign toasts) keeps an *open-but-idle* tab "online", so it means "has the site open", not "actively clicking".
- **`GET /stats/members.json` is the public member count** (`ops.stats.member_count`, name `member_count`): the body is a **single bare integer** (`19`, valid JSON) counting every registered account, readable with no account so sign-ups can be watched from outside the site. **The count is the whole payload on purpose** — it is public, nothing else about the members is, and `tests/test_member_count.py` asserts the body is exactly the number. It is in `PUBLIC_URL_NAMES` and in `ReturningMemberMiddleware.EXEMPT_URL_NAMES` (a browser carrying `cb_member` must see the number, not `/welcome`), `stats` is a reserved username, and it is served `max-age=60`, so the edge may answer up to a minute behind.
- Register every new model in the Django admin by default (in the app's `admin.py`).
- **Prod env-var readiness is enforced by a system check** (`ops/checks.py`, active only when `DEBUG` is off). Missing **critical** vars (`SECRET_KEY`, `DATABASE_URL`, `FIELD_ENCRYPTION_KEY`) are Errors → they abort the release-phase `migrate` and block the deploy; missing **feature** vars (`TMDB_API_KEY`, `GOOGLE_*`, `APPLE_*`) are Warnings. When you add a new required env var, add it to the right tier there. Sign in with Apple also needs its domain-verification token served at `/.well-known/apple-developer-domain-association.txt` (from the `APPLE_DOMAIN_ASSOCIATION` env var).
- **Link INTO /guide with `ops.models.Faq.url_for("phrase in the question")`, never a hardcoded anchor.** A guide anchor is a slug minted from the question text, so a hardcoded `/guide/#…` goes dead the day an editor rewords that question — silently, since nothing errors and the link just stops landing anywhere. `url_for` looks the entry up (case-insensitive, visible entries only) and falls back to `/guide/` itself when it's missing or hidden. Tested in `tests/test_guide_links.py::TestFaqUrlFor`. (A handful of older templates still hardcode the score anchor; move them over when you touch them.) **A Guide answer is editable in `/admin`, so PROD is the authority on its text, not the dev DB** — prod carried hand-edits dev had never seen (the magic-link and cookie paragraphs in the privacy entry, the `[[coll:]]` examples in the Lens entry). A migration that rewrites an answer must start from the text read off prod, or it silently reverts editorial work on release; dev is re-synced from prod afterwards, never the other way round. Inside an answer, link a collection with a `[[coll:<slug>]]` token — `coll_links` runs on `faq.answer`, and a hardcoded `/canon/#<slug>` is a dead address since the drill-in moved to `#/c/<slug>`.
- **DB-backed config readiness ("Config Health").** The *env-var* check above has a sibling for **DB config** that can drift between environments (set up in dev, forgotten in prod): **`ops/config_manifest.py`** is the single declarative registry of what each environment must have — Settings keys, Campaign Reasons, LLM API keys, Prompts (by name), Scoring weights, Profile Questions, Guide/FAQ. **There is no "optional" tier** — everything listed is required; the only distinction is a requirement's **`kind`**:
  - **`seeded`** — created by a data migration, so it MUST be present in every environment *including the test DB* (a miss means a migration didn't land). This is what the gate hard-fails on.
  - **`env`** — per-environment/secret (LLM API keys), entered by hand and legitimately blank in dev/CI/a fresh prod. Reported but never gate-failing. (Genuinely optional things like homepage banners are simply **not in the manifest** — "required or not listed".)
  - `config_manifest.seeded_missing()` is the canonical "real problems" list (unmet `seeded`), and drives the gate exit code, the nav badge, and the page's red count.
- **When you add a new DB config dependency, add it to `requirements()`** — `TestConfigManifest::test_seeded_config_is_present_after_migrations` (asserts `seeded_missing()` is empty against the migrated test DB) then fails in CI if you forgot a seed migration. **For Settings the loop is fully closed:** `test_every_code_setting_is_registered` statically scans the source (whole-file, so multi-line calls count) for every literal `Setting.get/lines/choice(...)` / `_setting_int(...)` key and fails unless it's in `REQUIRED_SETTINGS` (→ must be seeded) or `OPTIONAL_SETTINGS` (a conscious "has a code fallback, won't seed"). So a brand-new setting can't silently skip both seeding and the allowlist.
- **Consumers of the manifest:** the **`check_config` management command** (`--check` exits non-zero only on `seeded` misses; wired into `/deploy` Stage ⑨ as an advisory post-migrate prod gate — `env` misses report but don't fail), a **`checks.py` system check** (`ops.W002`, Warnings-only + DB-error-tolerant because it runs *pre*-migrate, so it can't validate a just-added seed and must never abort the release `migrate`), the **`/admin` → Config Health** page (`siteadmin:config_health`, an Ops-section node styled like the other admin list pages), and a nav badge (`ops.context_processors.config_health_badge`, counts `seeded` misses only so per-env-blank LLM keys don't keep it lit, `/admin`-scoped). The manifest is a *detector*, it doesn't seed anything — seeded config still travels via migrations exactly as before.
- **Uploaded media (e.g. admin homepage-banner images) uses S3-compatible object storage in prod; local filesystem in dev.** Heroku's dyno disk is ephemeral AND Django only serves `/media/` when `DEBUG` is on (the `static()` route in `cinebrats/urls.py` is dev-only), so a local-storage upload in prod both 404s and vanishes on restart. When **`AWS_STORAGE_BUCKET_NAME`** is set, `settings.py` swaps the DEFAULT file store to django-storages' `storages.backends.s3.S3Storage` (unsigned public URLs, no per-object ACL). Provider-agnostic: **AWS S3** (bucket + region + `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY`) or **Cloudflare R2** (same, plus `AWS_S3_ENDPOINT_URL` and a public `AWS_S3_CUSTOM_DOMAIN`). Unset (dev/tests/CI) → local `FileSystemStorage`, so nothing external is required to run. `AWS_STORAGE_BUCKET_NAME` is a **feature** env var in `ops/checks.py` (warns in prod until set). The built-in `HERO_MEDIA` stills/clips are **committed static files** (WhiteNoise), a separate path that never needed object storage.
- Ordering/sorting is a presentation-layer concern — do not store display-order columns in the DB. (`Collection.created_at` — added `catalog/0033`, backfilled from each collection's earliest membership — is a genuine "added to the site" timestamp, not a display-order column; the admin collections list shows it and sorts newest-first within each Lens group.) **Sanctioned exception:** `campaigns.CampaignReason.position` (`campaigns/0008`) IS a stored display-order column — the admin sets the order reasons appear in the end-user pickers by **drag/drop** on `/admin/campaign-reasons/` (posts to `siteadmin:campaign_reason_reorder`, which rewrites `position` 0..n within a `campaign_type`). Allowed because the order is editorial and arbitrary — derivable from no natural key. `CampaignReason.Meta.ordering = [campaign_type, position, label]`, so every reason queryset (the end-user picker and the admin list) inherits it for free. **Second sanctioned exception:** `tracks.TrackFilm.position` — a member's own ordering of the films in a Track, meaningful when `Track.is_ranked` is true. Same justification: the order is the user's arbitrary editorial choice, derivable from no natural key. **Third:** `tracks.Track.position` (`tracks/0009`) — the member's own top-down order of their track LIST, set by dragging a collapsed track's bar (`POST /tracks/reorder/` → `tracks.services.reorder_tracks`, which ignores slugs that aren't theirs and appends any track the client left out). Same justification again. `Track.Meta.ordering = [position, -created_at, -id]`, so an untouched track (position 0) still lists newest-first — and **any queryset that renders tracks must not re-spell its own `order_by`** (`_home_tracks` did, which made a drag look like it hadn't saved).
- Apps: `catalog` (canon: lenses, collections, films, collection_films) — DONE; `accounts` (users, user_films, goals) — DONE; `scoring` (user_scores cache + `mutations.py` service layer + `ScoreEvent`/`ScoreEventItem` ledger + `timeline.py` + `recompute_scores`/`reconcile_ledger` commands) — DONE; `ai` (agentic collection-build pipeline — see its section above) — DONE; `campaigns` (community collection-change requests — see its section above) — DONE; `siteadmin` (staff console) — DONE; `ops` (settings/faq/middleware + `InfraNotification` admin-alert feed) — DONE; `tracking` (the generic per-user "Things You're Tracking" feed — see its section below) — DONE; `webhooks` (per-user outbound film-log webhooks — see its section below) — DONE; `tracks` (member-made film lists — see its section below) — DONE except the public `/t/<slug>/` page; `canon_stats` deferred (max computed live).

## Testing, linting & deployment

- **Django 5.2 LTS** (upgraded from 4.2 LTS, which reached end-of-life with unpatched CVEs — 4.2.30 was its final release). Pin stays on the 5.2 LTS line; take its patch releases promptly. Note historical migrations emit `RemovedInDjango60Warning: CheckConstraint.check is deprecated in favor of .condition` — harmless now, but it must be resolved before any Django 6.0 move.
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
- **Deploy: run `/deploy`** (`.claude/commands/deploy.md`) — the staged local→prod pipeline (static analysis → tests → CLAUDE.md sync → commit + push to GitHub → gated Heroku deploy → live health check → per-stage report). Prod is **Heroku app `cinebrats`**; deploys push `main`; the release phase auto-runs migrations. **Pushing to GitHub does not deploy** — Heroku has no GitHub integration, so prod only changes on `git push heroku main` (the `heroku` remote is `https://git.heroku.com/cinebrats.git`). Each macOS account needs `heroku login` once (credentials live in that account's `~/.netrc`), and each fresh clone needs `heroku git:remote -a cinebrats` once; `/deploy`'s preflight checks both. Confirm what's live with `heroku releases -a cinebrats -n 1`. **Commit messages and code comments must never mention "Claude", "Anthropic", or "AI"** (global rule).
- **Slash commands are tracked** under `.claude/commands/` (so every git worktree gets them on checkout); `.claude/settings.local.json` is gitignored (personal). Note `/deploy`'s `git add -A` now also versions any `.claude/` edits.
- **Permission prompts are configured in `.claude/settings.json`, NOT in this file** — CLAUDE.md is instructions, it cannot grant permissions. That tracked file allowlists the routine local loop (venv tooling, `manage.py`, read-only git/heroku, file inspection) so it runs without prompting, and every worktree inherits it. **Deliberately still prompting: `git push heroku` and any `heroku run` that isn't one of the read-only checks** — those are the two ways to touch production, and a deploy restarts the web dyno under any in-flight AI build. `heroku pg:reset`, `apps:destroy`, `config:unset` and force-pushes are denied outright. Widen it by adding a prefix rule there, not here. **Do NOT prefix a Bash call with `cd` into the repo** — the working directory is already the repo root and persists between calls, and permission rules match a PREFIX of the whole command string, so a leading `cd …` stops every allow rule from matching and the command prompts anyway. (The checkout lives at different paths on different accounts — `/Users/jonathanpowers/repos/cinebrats` lowercase on one, `/Users/jpowers/Repos/cinebrats` on another — another reason not to hardcode the path.) Start the command with the tool itself; pipes and `&&` after it are fine, since only the prefix has to match.
- **Parallel work via git worktrees: run `/wt <topic>`** (`.claude/commands/wt.md`) from any checkout to create a fully-bootstrapped sibling worktree — new branch, copied `.env` (gitignored), own `.venv`, and its **own Postgres DB** (`cinebrats_<branch>`, so migrations/dev-server never clash with the shared `cinebrats_db`) + migrate. Then open a second Claude Code instance there for no-wait parallel work. **Deploy only from the main checkout** (never `/deploy` from two worktrees at once); if two branches both add a `catalog/00XX` migration, regenerate one after merging.

## UI conventions

- **RULE — mobile is mandatory for every change.** Any new feature, page, component, or UI change MUST account for mobile from the start (not as a follow-up): verify it looks and works well at ≤640px (and ideally the 400/380px small-screen sizes) before considering it done. This is the expected default, not an optional polish pass — a change that only works on desktop is incomplete. When you build or touch any user-facing UI, add/adjust the `@media (max-width:640px)` styling in the same change and sanity-check the phone layout (no horizontal overflow, tap targets usable, 16px inputs, readable text).
- **Mobile breakpoint = `640px`.** Responsive/phone styling is done with additive `@media (max-width:640px){…}` blocks (a few `400/380px` blocks for the smallest screens) so desktop (≥641px) is never altered — new mobile CSS must be scoped this way, not by editing existing desktop rules. The shared chrome in `base.html` compacts the top bar on phones (drops the decorative barcode + the top-bar score readout — the score stays reachable via avatar → Profile) and the footer (`_site_footer.html` / `_tmdb_attribution.html`) wraps into a stacked block; the film modal (`_film_modal_css.html` + the inline copy in `discover.html`, kept in sync) goes near-full-width with `max-height:92vh` internal scroll, its action buttons collapse to **"Log it" + a "More" dropdown** on phones (the extra actions live in `.actions__extra`, which is `display:contents` on desktop — inline, unchanged — and a positioned menu at ≤640px, toggled by `[data-actions-more]`), and the rating slider's `.rateslider__track/__thumb/__stop` carry `touch-action:none` so a touch-drag sets the rating instead of scrolling the page. Every top-level page (home, canon, guide, logger, profile) has its own `@media (max-width:640px)` pass. Inputs on mobile use `font-size:16px` to avoid iOS focus-zoom. Prefer safe-additive overflow guards (`min-width:0` on flex children, `max-width:100%` on media, `overflow-wrap:anywhere`, wrapping wide content in `overflow-x:auto`) over changing desktop layout.
- **No card on `/settings` has a Save button of its own — the page has ONE** (`.set-fab`, top right, submitting `#profile-form`). A new card's fields join that form with `form="profile-form"` and are written from the `form == "profile"` branch of `account_settings`; a card whose blank state is a real answer also submits a sentinel (see the wholesale-replace rule). Instant toggles and one-off actions (Add webhook, Copy secret, the Letterboxd import) are not saves and keep their own controls. Tested in `tests/test_ai_companion.py::TestTheSettingsCard`.
- **`/settings` is collapsible cards, collapsed by default.** Every `.setcard` on `/settings` (and every `.trk-sub` sub-box inside "Things You're Tracking") is an expand/collapse box that starts **collapsed** — the header toggles it (chevron via CSS `::after`, `.is-open` class added by JS; hidden bodies use `.setcard:not(.is-open) > .setcard__body`). The **Save button** (`.set-fab`, which submits the Profile form via `form=`) is **fixed to the viewport's top-right corner** just under the navbar — sticky while scrolling, always visible, with `z-index` below the avatar dropdown so opening that menu covers it rather than clashing (moved off a bottom-right FAB that collided with the guide `?` fab). Add a new settings card as a `.setcard` and it inherits the collapse behavior for free.
- **The top bar's QUICK-LOG — the `+` beside the search ring (`partials/_log_film*.html`, member-only).** Logging a film you have just seen is the thing a member does most, and it used to mean going to `/logger` first; the control now rides in the site chrome and works from any page. It searches **all of TMDB**, and picking a result **ingests the film** and opens the standard film modal to rate and date it.
  - **It reuses the Logger's two endpoints verbatim** — `logger_search` and `logger_add_film` — so there is ONE ingestion path and one scoring path, and a film logged from the bar scores exactly as one logged on `/logger`. Do not add a parallel endpoint for it.
  - It adds **`.allow-log`** to `#film-modal` before opening, because `/logger` hides the modal's own "Log it" button (its grid has a rate-and-save row instead) and this is the one place on that page where logging IS the point. Harmless on every other page.
  - Shares the canon search's overlay/box styling — they are siblings in the bar, so they are siblings on screen. The synopsis is deliberately NOT shown: three lines of plot on a row you are only identifying a film in, when the director is the thing that separates two films of the same name. Only the canon case is marked; a chip reading "not in canon" on every other row would be a label on the default. `canon` comes from `get_canon_index()["canon_film_ids"]`, NOT from "do we hold the film" — a film in no collection, or one a campaign orphaned, is held but out of the canon.
  - **`logger_search` names the director, and that costs a credits call per film we do NOT hold** (`_tmdb_directors`, capped at `_DIRECTOR_LOOKUP_MAX` = the screenful, run in a thread pool). TMDB's search payload carries no director, so there is no cheaper way; a film we already hold reads `Film.director` from the row it was fetching anyway, which is most of them. A lookup that fails leaves the row standing with no director rather than failing the search. This relaxes the old "ONE TMDB call per query" rule for this endpoint — measured at ~450–560ms for a full screenful against ~250ms before, behind the client's 220ms debounce.
  - **Both search endpoints return ONLY what the shared row shows** (`tmdb_id · title · year · director · seen · canon`). The poster and the synopsis were dropped from the row, so they were dropped from the payload too — shipping a field nothing renders is bytes wasted and a trap for the next reader. `tests/test_logger_single.py` asserts the key set exactly.
  - **Picking a result opens the modal with `{expand: true}`**, landing straight on the rating panel: you reached the film from a box called "Log a film", so acting on it is the intent. For a film already logged that panel arrives preset with the stored rating and watch date, a **Save Changes** button and an Unlog — which is what makes the LOGGED chip a route to changing them rather than a dead end. Tested in `tests/test_quick_log.py`.
  - The bar's round controls (`+`, search, avatar) are one cluster: **every adjacent pair takes the same `-0.6rem` pull-in** (`-0.2rem` at ≤640px, where the row gap is already smaller). With only `.barsearch + .menu` pulled in, the `+` sat a full row-gap from search and half a gap from the avatar.
- **THREE film-search lists render ONE shared result row — `partials/_result_row.html`, `window.CBRow` (`.cbrow`).** The top bar's canon search, the top bar's quick-log and **the Logger's Single Film mode** all show results from the same two endpoints. They were written separately and drifted (one listing compact lines while another grew posters and three-line synopses), which is the whole reason the row is now a single definition included once in `base.html`: sameness is structural, not a thing to remember. A change to a row lands in all three by construction. **Build a new film-result list through `CBRow`, not beside it** — `tests/test_result_row.py` fails if one of the old per-list class families comes back.
  - The row is `title · director … [IN CANON] [LOGGED] year`. **The last slot is `.cbrow__tail`, named for its POSITION not for "year"** — a collection row puts its lens there. It is always last: every row has one, so it is the column the eye reads down, and a mark placed after it would shunt it out of line.
  - **The builder emits no payload, only `data-i`** — the index into the caller's own results array. Each list reads the hit back out of that array on click, so the row stays the same markup whatever the list is doing with it.
  - **`CBRow.markLogged(listEl, title)`** adds the LOGGED chip in place after the member logs a film from the modal, so a list you return to is not still claiming the film is unlogged. Matched by TITLE (the `cb:film-logged` payload carries no TMDB id) — fine for a list of at most sixteen, and it only ever ADDS a mark. All three lists call it on that event.
  - **IN CANON** (does logging it move the score) and **LOGGED** (is this a re-rate) are chips of one shape, separated only by colour. Only the positive case of each is marked — a chip reading "not in canon" on every other row is a label on the default, which is noise.
  - The **director** is what distinguishes two films of the same name when the year cannot, so it is on both lists; it is the first thing dropped at ≤640px. `canon_search`'s index carries it (`"d"`, which is why `_SHAPE` went to 3) so the held half costs nothing; the TMDB half pays `_tmdb_directors`.
- **A film modal opened from a list shows a BREADCRUMB back to it (`.fmcrumb`, `CBFilmModal.setReturn(label)`).** Both top-bar modals — the canon search and the quick-log — **hide rather than close** when they open a film, keeping the query and the rendered rows, and arm the crumb with the same wording — **"Return to search results"** — because from either modal that is exactly where it goes.
  - **The crumb only closes the film modal**; the opener restores itself on the `cb:film-modal-closed` event it already listens for. One mechanism, so the crumb, ✕, backdrop and Escape cannot disagree about where "back" goes.
  - It is armed **per-open** and cleared in `close()` — otherwise a modal opened from a tile later would inherit a trail back to a list the member left long ago. A film opened from anywhere else shows no crumb.
  - Both openers need the same two guards the canon search already had: the resume is **deferred with `setTimeout(resume, 0)`** (all three listen for Escape on `document`, so resuming inside that event let the opener's own handler see an open box and close it again), and following a `[data-cdx]` collection link out of the film modal **closes** the opener rather than springing it open over the collection underneath.
- **`window.CBToast` is the site-wide toast — and it is DEFINED TWICE, so both call shapes must keep working.** `base.html` defines the two-argument form, `CBToast(msg, kind)` with `kind` `'' | 'ok' | 'error' | 'remove'`, in its own host element so a Django flash message and a toast cannot overwrite each other. **`partials/_film_modal_js.html` REPLACES it** on every page carrying the film modal with the four-argument form `CBToast(prefix, boldName, suffix, kind)` ("Logged **Heat**."). That override used to treat a two-argument call's kind as the bold name, so `CBToast('Answer updated.', 'ok')` rendered "Answer updated.**ok**" and every failure notice ended in "error"; it now recognises a kind by value (and the `'add'` kind base.html passes), colours the dot for every kind, and holds an error longer, exactly as base.html does. Change one definition and change the other; `/logger` keeps its own `CBLoggerToast` for the page's single toast element.
- **The top bar's search answers from TWO places — `GET /search/` (`catalog.views.top_search`, member-only).** It searches **titles only**, films and collection names, and merges what we hold with ONE TMDB title search so a member can reach a film the canon has never carried. Searching a director was dropped deliberately: with TMDB in the same list, a name returned their whole filmography twice over and buried the thing that was typed.
  - **The local half is `catalog/canon_search.py`** — one cached, viewer-free index of every collection title and every film title (canon or not, each flagged `c`), filtered in Python. It is **no longer shipped inline with every page**: `catalog.context_processors.canon_search_index` was removed, taking ~80KB off every member page, which is the whole reason the search became an endpoint.
  - **`canon_search._SHAPE` versions the index's SHAPE**, because `CanonVersion` tracks the canon's *data* and the DatabaseCache **survives a deploy** — a release that changes an entry's keys would otherwise read the previous release's index and `KeyError` on the first request. **Bump `_SHAPE` whenever an entry gains, loses or renames a key** (the same trap `scoring.scoring._INDEX_KEYS` guards, solved by versioning rather than shape-checking because this index is small).
  - **The TMDB half is `catalog.views._tmdb_half`**, capped twice: `_TMDB_DETAIL_MAX` candidates and whatever room the local half left of `_TOP_SEARCH_MAX`. A TMDB hit we already hold is dropped (it is in the local half with a real pk), one with no release date is dropped (`sync_film` would refuse it), and **an outage degrades to the local half alone** rather than erroring — the contract `logger_search` already keeps.
  - **Shorts are filtered by RUNTIME, which costs one detail call per candidate.** TMDB's search payload carries no runtime, no short flag, no Short genre, and `video` is False on everything — the detail fetch is the only way to tell. `_features_only` keeps anything at or above `_FEATURE_MINUTES` (41) **or with no runtime at all**, so a film TMDB has no data for is shown rather than silently dropped. Calls run in a thread pool and are capped at `_TMDB_DETAIL_MAX`.
  - **Picking a film SUSPENDS the search instead of closing it**, so shutting the film modal puts the same results back — same query, same rows, same marked row, nothing re-fetched. The wiring is one event: **`_film_modal_js.html`'s `close()` dispatches `cb:film-modal-closed`** (every exit funnels through it) and `_canon_search_js.html` listens. Three things that are each a bug if you touch them: the resume is **deferred with `setTimeout(resume, 0)`** (both files listen for Escape on `document`, so resuming inside that same event let the search's own handler see an open box and close it again); following a `[data-cdx]` collection link out of the modal **closes** the box (that is leaving, not backing up); and a failed TMDB ingest calls `resume()` so the box is never stranded hidden with no modal on top. Picking a *collection* closes outright. Tested in `tests/test_canon_search.py`.
- **Every number in a UI carries thousands separators.** Server side that is **`|commas`** (`accounts.templatetags.cb_text`, `{% load cb_text %}`); client side it is **`window.CBNum(n)`** (`base.html`). Same rule `scoring.fmt_points` already holds points to — `commas` is it for plain counts, and hands back anything that isn't a whole number untouched, so a points string passing through is never re-rounded. Tested in `tests/test_cb_text.py`.
- **Film modal — one standard component; the description is the only context-dependent part.** Clicking any film tile opens the same modal (poster, title, director · country · year, "Collections:", and the Seen / Reviews / Credits / Trailer / Analysis / Watch actions) — identical components everywhere. Each tile carries a single **`data-desc`** attribute that the modal displays; its value is decided **server-side per tile** (one source of truth), not by client logic:
  - Opened **within a Collection** (collection mosaics, goal cards) → the `CollectionFilm.justification` (falling back to the film's TMDB `overview` when the justification is blank).
  - Opened **anywhere else** (the All Films grid, the profile page) → the film's TMDB `overview`.
  Applies on `/canon` and `/profile`. (The modal markup/JS still lives in two copies — `discover.html` inline and `templates/partials/_film_modal*.html`; keep the two in sync until they're consolidated.) The shared modal opens via a **document-level delegated `[data-film]` click handler** — any element carrying the `data-film` + `data-*` payload opens it. The **profile score-timeline** uses this: a film subject is a `data-film` trigger (payload attached server-side by `accounts.views._enrich_timeline_films`, on both the first render and the "load more" endpoint), so **clicking a timeline film opens the modal, not TMDB**; collection subjects stay `#slug` links. TMDB now lives only *inside* the modal (the poster link).

- **TMDB attribution is REQUIRED and must stay** (TMDB API Terms of Use). The official TMDB logo + the exact disclaimer ("This product uses TMDB and the TMDB APIs but is not endorsed, certified, or otherwise approved by TMDB") render via `templates/partials/_tmdb_attribution.html` (TMDB's "Alt short (blue)" mark) — a subtle footer included by `base.html` (all app pages), paired on **one row** (`.footbar`) with the site legal footer (`templates/partials/_site_footer.html`, a non-commercial/non-affiliation line linking to `/guide/`). It is **not** on the marketing `home.html` (whose reel + posters are local static demo assets, not live TMDB content, so attribution isn't required there). Keep it wherever TMDB content/images show; the logo must stay less prominent than CineBrats branding. **Compliance guardrails:** cached TMDB data must not exceed **6 months** (the `refresh_tmdb` job enforces this); the free license is **non-commercial only** — adding ads, a paid tier, or funding donations would require a separate TMDB commercial agreement first; and **no TMDB content is ever fed into the AI pipeline's LLMs** (TMDB is queried only *after* the models pick films, to resolve them — keep that direction one-way).
- **Navigation:** the top nav is Logger · Canon · **Guide**. The top-right **avatar dropdown** has Profile · Settings · Log out, plus an **Admin** link (→ `/admin/`) shown only to `is_staff` users. (The **Guide** link replaced **Community** in the nav, and the old fixed **`?` guide fab was removed entirely**; the Community page is still built at `/community/` — member-only — but is no longer linked from the nav, part of the friends/family soft-launch de-emphasis of social features.) **The Guide *page* is now PUBLIC** (listed in `PUBLIC_URL_NAMES`, `ops/middleware.py`): it carries the site's **privacy policy, terms of use, IP/trademark & non-affiliation disclaimer, DMCA/takedown, account-deletion, and children's-data notices** (seeded FAQ entries, `ops/0061_faq_legal`; contact `hi@cinebrats.com`), which must be reachable without an account (Google/Apple sign-in review, pre-signup visitors). `home.html` surfaces them via a consent line under the sign-in buttons ("By continuing, you agree to our Terms & Privacy"). **Community (`/community/`) is built** (`community.html`, member-only): a leaderboard (rank by score/films/collections; `.lb__row` capped at `max-height` so rows don't balloon with few members), a recent-activity feed, the site-wide campaigns directory, and the editorial-voting panel.
- **PUBLIC FRONT DOOR + GUEST MODE — logged-out visitors can use the app before signing in.** The old login wall is gone: the **Logger is the public homepage** (`path("", LoggerView.as_view(), name="home")`; also at `/logger/`) and the **Canon is publicly browsable** (`/canon/`). The marketing landing lives at **`/welcome/`** (`HomeView`; `home.html`) — now the **returning-member re-entry page** (logged-out members with the `cb_member` cookie land here; `HomeView` redirects *signed-in* users to `/canon`). Its copy is member-facing ("Welcome back. You CineBrat." · "Log In with Google/Apple" · no "already a member" line), and the right-panel **scrolling film reel** flexes to fill the freed space. The homepage does **not** link/trigger the pitch modal (the old score-word trigger is gone; only a manual `?pitch=1` deep-link opens it there).
  - **"What is CineBrats?" pitch modal — reusable partial `partials/_pitch_modal.html`** (extracted from `home.html`: markup + scoped CSS + the two-phase animation JS). Opened by any **`[data-open-pitch]`** trigger or a `?pitch=1` deep-link. Its CTA is **not** sign-in buttons — it's a framed box ("To get started, rate 10 films you've already seen…") with a **"Let's Go!"** button routing to **`/logger/`**. Needs `pitch_films` + `pitch_collections` in context via **`catalog.views.pitch_modal_context()`** (used by `HomeView`, and by `DiscoverView`/`FaqListView` for anon).
  - **Learn-more CTA toast — `partials/_learn_more_toast.html`** (persistent, **non-dismissable** bottom-left pill; ranked at the base of the `base.html` toast stack, which now matches `.learn-toast`). Copy: "CineBrats measures your film literacy, and charts a path to go deeper. **Learn more**" — where "Learn more" is a `[data-open-pitch]` trigger opening the pitch modal. Shown on **`/canon` and `/guide`** to logged-out visitors **only when the `cb_member` cookie is absent** (a returning member never sees it). Both partials are included together (toast needs the modal) in `discover.html` + `faq.html` under `{% if not user.is_authenticated and request.COOKIES.cb_member != 'true' %}`. **`/guide` is exempt from the `ReturningMemberMiddleware` `/welcome` redirect** (added to its `EXEMPT_PREFIXES`) so a logged-out member can still read the legal pages. Tested in `tests/test_public_canon.py::TestLearnMoreToast` + `tests/test_returning_member.py`. `PUBLIC_URL_NAMES` now includes `home`/`logger`/`logger_films`/`canon`/`welcome` (plus `guide` + the profile routes). `LoggerView`/`_pick_unseen`/`logger_films` were made anon-safe (guard every `request.user` query with `is_authenticated`).
  - **Guests rate films + set goals locally, saved to the DB on sign-in.** All guest state lives in the browser (`localStorage`) via **`window.CBGuest`** (`partials/_guest_mode.html`, included by `base.html` for anon): film ratings + goals (3 max), reflected onto tiles/goal-buttons, and a **live client-side Cinephilia Score** that climbs as they rate. The score is computed in-browser from the **`#guest-canon`** data island (`scoring.guest_scoring_payload()` → per-film value + per-collection completion bonus + max; emitted by `DiscoverView` **and** `LoggerView` for anon only). Both film-modal copies (the canon inline one **and** the shared `partials/_film_modal_js.html`) plus the Logger drag-to-rate branch to `CBGuest` when `window.CBGuest` exists (guest) instead of POSTing; the top-bar shows a live guest score band (`[data-guest-score]`). **Score animations for guests** run through `CBGuest.fx(rose)` — glow/swell always + fireworks when the score rose (a fresh log) — mirroring `base.html` `CBScore` for members. The **My Goals box renders for guests too**: `DiscoverView` ships `goal_recs` for *every* Collection to anon, and the goals IIFE is guest-aware (slots from `CBGuest`, toggle via `CBGuest`, re-renders on the `cb:guest-change` event `CBGuest` fires). The **Logger shows a bottom-left confirmation toast on every rate/unrate** (`lgToast`) for members + guests, since its info/confirm pane is hidden on mobile. **Mobile-only guest nudge:** once a logged-out visitor rates **10 films** on the Logger (at ≤640px), a **second, persistent toast stacks above the confirmation toast** (`[data-canon-nudge]`, `.toast--nudge`) — "Next up: Check out the **Canon** and *set your goals*" (the phrase links to `/canon/`). It does **not** auto-dismiss; it stays (across rating + logger revisits) until the guest **visits `/canon`** (a `localStorage` flag `cb_canon_nudge_done` is set on the link click **and** on any anon Canon page load, `DiscoverView`) or **signs in** (the element is anon-only). Gated in JS by `window.CBGuest` + `matchMedia('(max-width:640px)')` + `CBGuest.filmCount() >= 10`; fires on the `cb:guest-change` event and on load. Tested in `tests/test_public_canon.py`. **Guest desktop onboarding mirrors a member's:** the Logger's "rank 10 films" **counter** + the at-10 "keep logging until bored, then head to Canon and set my goals" **lead** now render for anon too (the onb strip gate is `not user.is_authenticated or onboarding_state in (1,2)`), seeded from `CBGuest.filmCount()` and driven by `applyOnbState()` in the guest rate/unlog paths (same 10-film transition as members). It's desktop-only for free because `.lg-info` is `display:none` at ≤640px (where the mobile nudge above covers it); the member-only `.cb-onb-toast` (`partials/_onboarding.html`, gated to authed) never renders for guests, so `enterGoalsPhase`'s `if (toast)` guard skips it.
  - **Returning logged-out members land on `/welcome/` (`ops.middleware.ReturningMemberMiddleware`).** While a member is signed in (and hasn't opted out) we drop a first-party **`cb_member=true`** cookie on their device (set on any authenticated response — so it's present from their first signed-in response onward, incl. right after signup; httponly, `SameSite=Lax`, `Secure` in prod, ~400-day max-age). When that browser later hits the site **logged out**, any real page navigation (an HTML `GET` carrying the cookie) is **redirected to `/welcome/`** — the marketing landing / re-login nudge — instead of the guest Logger. Signed-in users are never redirected here (the cookie is "not used" while logged in; the Logger still routes them to `/canon`). Exemptions so nothing breaks: the `/welcome` page itself (no loop), `/accounts/` · `/admin/` · `/static/` · `/media/` · `/.well-known/`, and any non-HTML request (XHR/JSON, card PNGs / OG unfurls pass through). The middleware sits **after** `AuthenticationMiddleware` and **before** `LoginRequiredMiddleware` so its `/welcome` redirect wins over default-deny. **Opt-out:** the `/settings` "Nit Picky Stuff" → **"Remember this device"** instant toggle sets `accounts.User.member_cookie_disabled` (`accounts/0034`); when opted out the middleware **deletes** the cookie on the member's next authenticated response and never sets it again. Tested in `tests/test_returning_member.py`.
  - **The Logger's pool defaults to the SPINE** (`LoggerView.FIRST_DEFAULT_COLLECTION = "Greatest 250 Films of All Time"`), falling back to whatever carries `is_spine=True` — matching on the title alone would silently drop the default to "All films" if it were ever renamed. (It used to default to the 21st-century list.) Tested in `tests/test_logger2.py::TestLoggerPage`.
  - **Save-on-sign-in migration:** `base.html` (authed) runs a one-time flush POSTing the localStorage ratings/goals to **`POST /guest/import/`** (`catalog.views.guest_import`, `login_required`), which creates `UserFilm` + `Goal` rows **idempotently** (existing entries never clobbered, goals honor the cap — the import is purely **additive**, so a returning user keeps all prior logs/goals/settings), clears localStorage, toasts "Saved your N ratings and M goals," and (for a `paired` sign-up) persists the three taste answers + stamps `last_ai_use_at`. **It does NOT set `onboarding_state`** — a fresh account already defaults to state 2 (the welcome toast; see the Onboarding state note), and an import must never regress a returning user off state 3. The endpoint **returns the freshly-computed `score`/`pct`** (via `scoring.user_score`, `fmt_points`-formatted) and the flush script calls `CBScore.roll(...)` with it — the page was server-rendered *before* the flush, so its top-bar score reads 0 until this rolls it up to the real value (no reload; the jump also plays the fireworks). Same-browser only (localStorage is per-device). Tested: `scoring/tests.py::GuestImportTests` (incl. `test_import_is_additive_for_a_returning_user`) + `GuestScoringPayloadTests`.
  - **Onboarding state — a 4-value machine** (`accounts.User.onboarding_state`, `accounts/0032`): **0** = anon, <10 films · **1** = anon, 10+ films · **2** = signed in, showing the one-time post-signup "Welcome! Things to do" checklist toast · **3** = dismissed (terminal). States 0/1 are **anonymous, cookie-only** (`cb_onb`, written by the guest-mode script) — the DB field only ever holds 2 or 3 and a **DB check constraint enforces 2..3** (validators too); every fresh account **defaults to 2**. The welcome toast is `partials/_onboarding.html` (gated `onboarding_state == 2`), site-wide via `base.html`, dismiss → `POST /onboarding/dismiss/` → 3. Its copy is the **"Welcome! Things to do"** checklist (Log more films → `/logger`; set up your public profile → the user's profile; watch the films tied to your Goals → `/canon#goals`) + a beta line whose "feedback" links to the "What new features…" FAQ (`ops/0073`). The old bottom-right **beta notice was removed** (its message folded into this toast; the `beta_notice_dismissed` field/endpoint remain, now unused). Migration `0032` set all existing members to 3 (no surprise toast). The old 6-state machine, per-action `advance_onboarding` transitions, the mobile-welcome modal (`mobile_welcome_pending`, `mobile_welcome_ack`, `_is_mobile`), and the guest `.cb-onb-toast`/`applyOnbState`/`data-canon-nudge` mechanics were all **removed** with the logger swap; the guest 10-film milestone now just opens the pairing modal (and fires `reached_10_films`).
  - **Django `{# #}` comments must stay single-line** in the guest partials/anon blocks — a multi-line `{# #}` leaks as literal text (it did, into the top nav). Use `{% comment %}…{% endcomment %}` for multi-line; `tests/test_public_canon.py` guards against the leak.
  - **Site-wide sign-in surface:** `partials/_signin_modal.html` (a "What is CineBrats?" + Google/Apple modal with a live "you've rated N films / M goals — sign in to save" line, `window.CBSignin.open()`, opened by any **`[data-open-signin]`** trigger), anon-only via `base.html`. (The old persistent bottom-left **guest toast** — `partials/_guest_toast.html` — was **removed entirely** from the codebase; don't reintroduce it.)
  - **Canon is BROWSE-ONLY for logged-out visitors.** `/canon/` is publicly browsable, but every member-only affordance is hidden for anon (server-side `{% if user.is_authenticated %}` gates in `discover.html`): the **My Goals** box, the whole-canon **statbox** ("Entire CineBrats Canon" + "My Numbers"), each **Lens** progress meter (`.lensmeter`, incl. the All Films one), each collection's **seen / not-seen / completed** chips and **Add to Goals** button (only the **Dossier** button remains), the film modal's **Log it** button, the All Films **seen/not-seen filter + facts**, and the filter box's **"Almost completed" / "Hide completed"** checkboxes. Members get the full UI unchanged. Tested in `tests/test_public_canon.py` (`test_anon_canon_is_browse_only_with_signin` / `test_member_canon_has_full_ui`).
  - **A logged-out visitor opening a public profile just sees the profile** — no forced sign-in modal (the earlier auto-open was removed; a shareable profile should render cleanly for anyone). The only nudge is a dismissible bottom-left "Join free" pill; sign-in stays reachable because the profile's `/settings` links (About Me box / avatar) still open the sign-in modal, and member-only affordances (`/logger` links, film-tile interactions) are neutralized for anon.
  - Funnel events: `public_logger_view` / `public_canon_view` (anon landed), `signin_modal_opened`, `signup_click{placement:"signin-modal"}`, plus `guest-toast-signup` / `signin-topbar` click attrs.
- **Logged-out visitors on a public profile** also get the showcase-and-funnel treatment (`profile.html`, gated on `not user.is_authenticated`): only **`/logger…`** links are **neutralized to plain text client-side** (`/canon…` is now public, so those stay live) and the film tiles are made non-interactive — **the navbar is left untouched** (the neutralizer skips `.topbar`). A dismissible **sign-up pitch toast** (bottom-left) links to `/welcome`.
- **Profiles are PUBLIC by default; a per-user privacy toggle can hide one.** `accounts.User.profile_private` (BooleanField, **default False** = public) is set from a **Privacy** card on `/settings` ("Make my profile private"). When True, `ProfileView` / `profile_timeline` / `profile_card` / `profile_card_instagram` **404 to everyone except the owner**. `profile`, `profile_timeline`, `profile_card`, and `profile_card_instagram` are in `PUBLIC_URL_NAMES` (reachable without an account) so public profiles unfurl and load for logged-out visitors.
- **Shareable score cards = the growth engine (`accounts/card.py`).** All rendered **server-side with Pillow** (no headless browser) from bundled OFL fonts in `accounts/fonts/` (Archivo variable + IBM Plex Mono — Pillow needs real TTFs), **cached** in the Django cache keyed by `UserScore.updated_at` (the score version), served `Cache-Control: public, max-age=86400`, and **404 for non-owners of a private profile**. Three surfaces:
  - **OG card** — `render_card`, a 1200×630 landscape PNG at **`/<slug>/card.png`** (`profile_card`), used as the profile's `og:image` / `twitter:card=summary_large_image` (gated off `profile_private`), so pasting a profile link into social/chat/Slack/iMessage unfurls a branded card showing name · Cinephilia Score · % of canon · films/collections · a decades-coverage strip · the URL. (This is also the image X unfurls when the profile URL is tweeted.) `_card_data(profile)` assembles the figures via `fmt_points`.
  - **Instagram card** — `render_instagram_card`, a **1080×1350 portrait** PNG at **`/<slug>/card-instagram.png`** (`profile_card_instagram`), deliberately minimal + message-forward ("I'M A FILM DORK." + "I've seen N of the M greatest films of all time. My Cinephilia Score is X." + URL) — the whole pitch is baked into the image because Instagram can't pre-fill a caption from a web share. **Both figures in "seen X of the Y greatest films" are CANON counts** (`_instagram_card_data` intersects the member's log with `get_canon_index()["canon_film_ids"]`): a log also holds films in no collection, and counting those printed "1898 of the 1120". The OG card's decade strip is canon-only for the same reason, and every count on a card goes through `accounts.card._count` for its thousands separator. Tested in `tests/test_profile_share.py::TestTheCardCountsCanonFilms`.
  - Both card routes are in `PUBLIC_URL_NAMES` and sit **before** the `<slug:slug>/` catch-all in `cinebrats/urls.py`.
- **The card design carries NO "standing"** — the `cinephilia_tiers` named-tier ladder AND the percentile ranking were **removed entirely** (see the scoring note): `percentile_and_tier`/`tier_ladder` are gone, the `cinephilia_tiers` Setting is deleted (`scoring/0008`), and neither card nor the profile shows a tier or "Top X%".
- **In-app Share control** (owner-only, public-only, under the profile name, **outside** the `#live-top` swap region so listeners survive a log/unlog refresh). **Exactly two items:** **Copy public URL** (copies the page's own address, `https://cinebrats.com/<slug>/`, to the clipboard — nothing else, no pitch text) and **Download score card** (the Instagram-format PNG). The earlier Share to X / Share to Instagram / Copy Share Text / native Share… items were removed — four ways to say one thing. Tested in `tests/test_profile_share.py::TestShareControl`.
- **Google Search Console is set up for `https://cinebrats.com/`** (a URL-prefix
  property, owned by the Google account that added it). Ownership is proved by
  a file Google names and fetches from the site root: `ops.seo.GOOGLE_VERIFICATION_FILES`
  lists the names, `google_site_verification` serves exactly those and 404s any
  other `google….html`, so nobody can claim the site by asking for a name of
  their own. **Never remove an entry** — Google re-checks the file and drops
  the owner when it is gone. The route is public and exempt from the
  returning-member redirect. Tested in `tests/test_search_console.py`.
- **Analytics: Umami Cloud** (cookieless, first-party — generally no consent banner needed). The tracker is `templates/partials/_analytics.html` (included by `base.html` + the standalone `home.html`), loading **only when `UMAMI_WEBSITE_ID` is set** (a feature env var in `ops/checks.py`; `UMAMI_SRC` defaults to the cloud script) **AND the `cb_notrack` cookie is absent** (the per-device opt-out below). It exposes the null-safe **`window.cbTrack(name, props)`** — always call events through it. **Funnel events** wired into the flow: `pitch_opened` + `signup_click{provider}` (homepage), `reached_10_films{same_session}` (logger), `reached_3_goals` (canon), `reached_profile` (owner's profile). **Per-session Visitor-flow events** (drive the `/admin` Visitors checklist): `film_rated` (each new guest rating), `logger_filter` (changed the pool filter), `pairing_answered` / `pairing_submit` / `pairing_more_films` / `pairing_results` (the pairing modal steps), `signup_google` / `signup_apple` (results-modal provider clicks), and **`signed_up`** — the true conversion, fired **once** on the first page after account creation via the allauth `user_signed_up` signal (`accounts/signals.py`) → a one-shot session flag popped by `catalog.context_processors` → `base.html`.
- **In-admin analytics — `/admin` → Analytics → Visitors** (`siteadmin.views.analytics_visitors` + `analytics_visitors_data` + `analytics_session_activity`; client `templates/siteadmin/visitors.html`). A **live, read-only passthrough** of the Umami REST API (`siteadmin/umami.py`, auth `x-umami-api-key`, a **required** `User-Agent` or Cloudflare 403s) — **nothing is persisted in the DB**. Lists every session (72h default; range buttons 72h/week/month/all; async fetch with a spinner; paginated 25/row client-side); expanding a row lazy-loads that session's **pages visited** + a **✓/✗ onboarding checklist** built from the events above (the funnel's **Sign Up** card has a third **amber "Clicked Google/Apple — didn't finish"** state — a `signup_google`/`signup_apple` event without `signed_up` — distinguishing an abandoned OAuth from a never-clicked session). The Umami client (`_get`) **retries transient 5xx / network blips** a few times before surfacing an error (fail-fast on 4xx), so a momentary Umami Cloud hiccup doesn't fail the page or fire a `notify_new_visitors` job alert. Powered by env vars **`UMAMI_API_KEY`** (per-environment secret, in `.env`/Heroku config; an `env` requirement in `ops/config_manifest.py`) + **`UMAMI_API_URL`** (defaults to `https://api.umami.is/v1`). Tested in `tests/test_admin_visitors.py` (network chokepoint mocked).
- **Per-device analytics opt-out — `/admin` → Cookies** (`siteadmin.views.cookies_*`). A staff button sets/clears the first-party **`cb_notrack`** cookie (server-set, `HttpOnly`, `SameSite=Lax`, `Secure` in prod, ~10y) which `_analytics.html` checks to suppress the tracker on that device — durable under iOS ITP, works logged-in or out. Per-device (tap on each device). Tested in `tests/test_admin_cookies.py`. `/admin` is not tracked (own base template). **Beyond funnels, discrete high-value controls carry a `data-umami-event` attribute** (Umami's built-in click tracking — no JS): nav (`nav-logger`/`nav-canon`/`nav-community`/`nav-score-profile`), `guide-open`, the canon tools (`canon-search`/`canon-random`/`canon-filter`), `goal-toggle`, and the film-modal actions (`film-log-open`/`film-reviews`/`film-credits`/`film-trailer`/`film-analysis`/`film-watch`/`film-poster-tmdb`, kept in sync across the two modal copies). `signup_click` also carries a `placement` prop (`hero`/`pitch`/`signin`) so new-signup CTAs are separable from returning sign-ins. To track a new control, add `data-umami-event="kebab-name"` — don't hand-roll a `cbTrack` call unless you need logic first. Data lives in **Umami's own dashboard** — we deliberately do **not** reproduce it; the siteadmin **Links** page (`/admin/links/`, `siteadmin.views.links_list`) just links out to it (the Umami URL is built from `UMAMI_WEBSITE_ID`). Add more external-tool links there.

- **Toasts, not banners, for all flash/feedback messages.** Every user-facing status message — including Django `messages`-framework flashes (success/error/info/warning) — must render as the **standard toast**: a dark pill anchored bottom-left with a small status-colored dot (green = ok, red = error), auto-dismissing. Never render these as inline alert/banner boxes.
  - Public pages: the shared partial `templates/partials/_message_toasts.html` (included by `base.html` and `home.html`) auto-renders `messages` as toasts using the `.toast` styles. Film-log feedback uses the page-level `CBToast`.
  - Admin console: `siteadmin/base.html` renders `messages` via `window.admToast(text, tag)` (the `.cbtoast` element).
  - Do **not** add new banner/alert styling for messages; route feedback through the existing toast. (Inline *form-field validation errors* shown next to their field are a separate thing and stay inline.)
- **Film-log score feedback is wired once, centrally — pages inherit it via events.** `base.html` owns `CBScore.roll(score, pct)` (the top-bar Cinephilia Score: **always** glow/swell, plus fireworks **only when the score rose**) and listens for the `cb:film-logged` / `cb:film-unlogged` document events, calling `roll()` with the server response in `detail.resp`. So a **log** raises the score → fireworks; an **unlog** lowers it → glow only. Any log/unlog action (the shared `partials/_film_modal_js.html`, or any future page) just does its fetch and **dispatches the standard event** — never call `CBScore.roll`/`CBFireworks.burst` or a per-page score-bump directly. A new page that includes the shared film-modal partial inherits the whole behavior for free.
- **"Back to Top" is a shared partial — `templates/partials/_back_to_top.html`** (`.cb-top` button, `[data-back-to-top]`): self-contained markup + scoped CSS + JS, desktop-only (hidden ≤640px), revealed after scrolling ~one viewport, smooth-scrolls to top. Included on the long pages — `/canon` (its own inline copy predates the partial), `/logger`, the profile, `/settings`, and `/guide`. Add it to any new long page with one `{% include %}`.
- **`/canon` browse aids (search · random-collection · filter/sort) are client-side, off the already-rendered DOM — no extra server payload.** The three pinned top-right tools in `templates/discover.html` all read the collection cards / film tiles that are already on the page: the **search** modal scans `.coll` names + `[data-film-id][data-title]` tiles; the **filter/sort** funnel shows/reorders `.coll` cards (each stamped with `data-decades`/`data-completed`/`data-sort-name`/`data-min-year`/`data-max-year`/`data-avg-year`/`data-created`/`data-remaining`, plus `data-spine` for the spine, which always sorts first). **Sorts:** Alphabetical (`data-sort-name`), **Release Date** (`data-avg-year` = the collection's average film release year), **Add Date** (`data-created` = `Collection.created_at`). **Filters:** **Hide completed** and **Almost completed** (`data-remaining` == 1, i.e. one unseen film left) — the two are **mutually exclusive** (checking one clears the other). Each lens box's card count in its header updates **live** as filters change (no page reload). The **random-collection** slot machine draws from a small `random-pool` JSON of not-yet-completed, non-spine collections. Deep-links to a collection use `#<slug>` (the global permalink handler scrolls to + expands it). Keep new browse features DOM-driven rather than adding server round-trips. **All collections in a lens are listed at once — no pagination** (the earlier 3-per-page `.collpager`/`PAGE_SIZE` pager and the Auteurs `.azbar` A–Z jump bar were both removed; the `window.canonReveal` deep-link hook went with them, since every card is always present). **Movements & Auteurs collections are permanently expanded** (`coll--static`: rendered `open`, chevron hidden, and a `preventDefault` on the summary swallows the disclosure toggle — header permalink/Goal buttons still fire); **Lists collections stay collapsible** (start collapsed). Per-film `collections_json` is a list of `{name, slug}` objects (the film modal links each collection). **The whole collapsed collection box is a click-to-expand target** — the native `<summary>` toggles on a click anywhere in the header; the only exceptions are the explicit action controls that `stopPropagation` (the permalink icon, the **Dossier** chip, and **Add to Goals**). **The collection title is two-stage:** while the section is **collapsed** the title just expands it; once **expanded** (or a permanently-open Movements/Auteurs box) the title opens the **Dossier modal** (`button.coll__namelink`; a title handler registered *before* the shared `[data-criteria]` handler gates this and `stopImmediatePropagation`s on the expand click). The **Dossier** chip opens the same per-collection modal in any state (`#criteria-modal` + the `#crit-store` hidden per-collection content in `discover.html`). The title deliberately **does NOT link to `/c/<slug>/`** — those collection pages carry community/campaign elements not exposed in the friends/family launch. (`/c/<slug>/` still exists + is tested; it's just unlinked from `/canon`.) **The Add to Goals control is a filled-green CTA** (`.coll__goal`, sized to match the sibling stat/Dossier chips) so it reads clearly as an action; the already-a-goal state is a quieter tinted `.is-on` pill. **On mobile the entire All Films section is hidden** (`#all-films{display:none}` in the ≤640px block; still in the DOM so search can find its films).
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


## Local Postgres (dev)

The dev database runs on **Homebrew Postgres 17** (`postgresql@17`), started by a **per-user launchd agent**
(`~/Library/LaunchAgents/com.jpowers.postgresql17.plist`, label `com.jpowers.postgresql17`, `RunAtLoad` +
`KeepAlive`, so it comes back after a reboot and after crashes). Nothing needs mounting or starting by hand.

- **Data dir:** `~/Library/Application Support/postgresql@17` (on the normal boot volume).
- **Port: `5433`**, not the default 5432 — `.env` sets `DATABASE_PORT=5433`. Any `psql`/`createdb`/`pg_isready`
  call must pass `-p 5433` (or `export PGPORT=5433`); without it they look for a server that isn't there.
- **Log:** `~/Library/Logs/postgresql@17-jpowers.log`.
- **Binaries:** `/opt/homebrew/opt/postgresql@17/bin/` (not on `PATH` by default).
- **Verify:** `/opt/homebrew/opt/postgresql@17/bin/pg_isready -p 5433` → accepting;
  `/opt/homebrew/opt/postgresql@17/bin/psql -p 5433 -l | grep cinebrats_db` lists the DB.
- **Restart if it's down:** `launchctl kickstart -k gui/$(id -u)/com.jpowers.postgresql17`
  (or `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.jpowers.postgresql17.plist` if it was unloaded).
- **Not managed by `brew services`** — `brew services list` shows both `postgresql@15` and `postgresql@17` as
  `none`; that's expected. Don't `brew services start` either of them, or you get a second cluster on 5432.
- **Ignore `postgresql@15` and `/opt/homebrew/var/postgresql@15`.** That symlink points at
  `/Volumes/PostgreSQL_Encrypted`, an encrypted disk image that belongs to a **different macOS user account**
  (`jonathanpowers`, under its own `~/.pg_sync`) and is never mounted here. The old "mount the sparsebundle,
  `brew services start postgresql@15`" recovery procedure does not apply to this account.
