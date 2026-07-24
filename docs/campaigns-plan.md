# Community Campaigns — implementation plan (locked)

A **campaign** is a member-driven, formal request to change a Collection's film
membership: **ADD** a film, **REMOVE** a film, or **REPLACE** one film with another.
Add/replace requests pass an AI sanity check first; then the campaign opens for
community voting and, if it gathers enough votes within a window, **auto-applies**
the change to the canon. Otherwise it expires.

This document is the definitive spec. It incorporates the adversarial review
(the retained-orphan scoring bug, the enact race, stale targets, the collection
PROTECT trap, the deploy/reaper gap) and every product decision made with the
owner. Build against it phase by phase.

## 1. Lifecycle

```
CREATE ─▶ [add/replace] VALIDATING ─accept─▶ VOTING ─Nth vote─▶ PASSED ─(bg thread)─▶ ENACTED
             │                        │          │
             └─reject─▶ VALIDATION_REJECTED       └─deadline & under-threshold─▶ EXPIRED (cron)
          [remove] ───────────────────▶ VOTING
   (proposer cancels, any pre-terminal) ─▶ WITHDRAWN
```

- **Active** = `VALIDATING | VOTING | PASSED` (non-terminal).
- **Terminal** = `VALIDATION_REJECTED | EXPIRED | ENACTED | WITHDRAWN` (four — no `FAILED`, no `SUPERSEDED`).
- Auto-enactment: the threshold-crossing vote flips `VOTING→PASSED` inside a
  row-locked transaction; a background thread (kicked via `transaction.on_commit`)
  runs `enact()` (`PASSED→ENACTED`) so the networked/scoring work is off the vote
  request. A cron safety-net reaps any `PASSED` left un-enacted; the admin **Enact**
  button is a manual override.

## 2. Schema changes

| Model | Change | Purpose |
|---|---|---|
| `campaigns.CampaignVote` | **+ `comment`** `CharField(max_length=140, blank, default="")` | optional per-vote comment |
| `catalog.CollectionFilm` | **+ `added_via_campaign`** `BooleanField(default=False)` | decorate campaign-added memberships |
| `catalog.CollectionFilm` | **+ `added_via_campaign_ref`** `IntegerField(null, blank)` | loose id of the campaign that added it (no FK — avoids catalog→campaigns coupling) |
| `catalog.Film` | **+ `orphaned_via_campaign`** `BooleanField(default=False, db_index=True)` | a film a campaign orphaned — **kept, not deleted**; excluded from all scoring/counts/surfaces |
| `campaigns.Campaign` | **`collection` on_delete `PROTECT`→`CASCADE`** | so collections stay deletable; a deleted collection's campaigns go with it |
| `campaigns.Campaign` | **− `result_acknowledged_at`** | replaced by `CampaignNotification` |
| `campaigns.Campaign` | **+ constraint** `one_active_campaign_per_user` | partial-unique on `proposer` where status ∈ active |
| `campaigns.Campaign` | **+ constraint** `one_active_remove_per_film` | partial-unique on `(collection, remove_film)` where active & remove_film set |
| `campaigns.Campaign` | **+ constraint** `one_active_add_per_film` | partial-unique on `(collection, new_film_tmdb_id)` where active & tmdb set |
| **new** `campaigns.CampaignNotification` | `user`, `campaign`, `kind`, `created_at`, `acknowledged_at`; unique`(user,campaign,kind)`; index`(user,acknowledged_at)` | per-user persistent toasts |
| `ai.Orchestration.Kind` | **+ `CAMPAIGN_VALIDATION`** | the validation job's run type |
| Prompt seed | **+ `campaign_validation`** (anthropic, no secondary) | the sanity-check prompt (Phase 4) |
| `ops.Setting` | `campaign_votes_required=10`, `campaign_voting_window_days=90` | already seeded |

`CampaignNotification.Kind`: `validation_accepted`, `validation_rejected`,
`approved`, `expired`.

## 3. Limits — enforced at UI **and** DB

- **1 active campaign per user (all collections):** partial-unique constraint on
  `proposer` where status ∈ active. Real DB constraint. UI disables "Start a
  campaign" with an explanation when the user already has one.
- **3 active campaigns per collection:** a **row-locked app-level check**
  (`select_for_update` on the `Collection` row, count active campaigns, then
  insert) — race-safe at the DB via locking, consistent with the codebase's
  no-trigger convention and the `editorial.MAX_OPEN_PER_TYPE` precedent. UI
  disables creation at 3.
- **No duplicate-target campaigns:** the two partial-unique constraints
  (`one_active_remove_per_film`, `one_active_add_per_film`) make it impossible for
  two active campaigns to remove — or add — the same film to the same collection.
  The create view also checks this for a friendly message, and rejects adding a
  film already in the collection / removing a film not in it. This eliminates the
  campaign-vs-campaign staleness that would otherwise need a `SUPERSEDED` state.
  (An *add* and a *remove* campaign for the same film are allowed — contradictory
  wishes that resolve by whichever enacts last.)

## 4. Create flow (on `/c/<slug>/`)

Member-only modal, gated by the limits above:
1. **Type** → Add / Remove / Replace.
2. **Films** — Add: TMDB search (reuse `catalog.tmdb.search_movie`) → pick a film,
   stored as a **snapshot** (`new_film_tmdb_id`/title/year/poster/overview), no
   `Film` row yet. Remove: pick a current member. Replace: both.
3. **Reasons** — multi-select of active `CampaignReason` scoped to the type; ≥1 required.
4. **Submit** → enforce limits + duplicate-target guard → create `Campaign`.
   Add/replace → `VALIDATING` + kick validation job + "validating…" toast.
   Remove → `VOTING` immediately (set `voting_opened_at`, `voting_deadline`,
   `votes_required` snapshot). **The create view must set `VOTING` explicitly for
   removes — the model default is `VALIDATING`.**

## 5. AI validation job (add/replace only)

Mirrors the build pipeline: `Orchestration.Kind.CAMPAIGN_VALIDATION` + a daemon
thread (spawned via `transaction.on_commit`, `close_old_connections`) running the
seeded **`campaign_validation`** prompt (collection name/lens/definition + proposed
film title/year/overview → `[[DECISION: ACCEPTED|REJECTED]]` + justification).
- **Accept** → open voting (`voting_opened_at=now`, `voting_deadline=now+window`,
  `votes_required=snapshot`), status `VOTING`, `CampaignNotification(validation_accepted)`.
- **Reject** → `VALIDATION_REJECTED`, `CampaignNotification(validation_rejected)` with reason.
- **Technical failure** → stays `VALIDATING`, pushes to `ops.InfraNotification`
  (per the jobs-error convention). A **dedicated reaper** (`reap_stalled_campaign_validations`,
  filtering `CAMPAIGN_VALIDATION`) flips the Campaign back for retry — the existing
  `reap_stalled_builds` filters `COLLECTION_BUILD` only and will NOT cover these.
- Note: `active_builds` filters `COLLECTION_BUILD`, so campaign validations do NOT
  block `/deploy` — acceptable (a killed short validation is cheap), which is
  exactly why the dedicated reaper is mandatory.

## 6. Voting UI (`/c/<slug>/`, the "Campaigns" box below the films box)

For each **active (VOTING)** campaign, a card: creator (avatar + profile link),
the proposal (add/remove/replace with posters), reasons (chips), **time remaining**,
**votes X/N** (progress), and the **voter list — who voted + their comments**
(profile links). Terminal campaigns (expired/enacted/etc.) live in a **"Past
campaigns" modal**, not the main page.
- **Vote** (hidden for the creator; one vote per campaign via `unique(campaign,user)`;
  **for-only**, no downvote). After voting: **Remove vote** (only while `VOTING`).
- **Comment**: optional ≤140-char input with a **live "N characters left"** counter.
- All vote/unvote actions are AJAX (CSRF-protected), re-rendering the card.
- The threshold-crossing vote runs in a `select_for_update` transaction on the
  Campaign row, re-checks `status==VOTING` under the lock, flips to `PASSED`, and
  kicks enactment via `transaction.on_commit`.
- **Comments are rendered with `textContent`/JSON-escaped client-side, never `innerHTML`.**

## 7. Auto-enactment (`campaigns.services.enact`)

Runs in a background thread; **idempotent** and **race-safe** (`select_for_update`
the campaign + re-check `status==PASSED`). Converges to the desired end state even
if an admin edited the same film mid-vote.
- **Add/Replace:** `sync_film(tmdb_id)` (update_or_create by tmdb_id → **same Film
  PK** if it existed → ratings preserved) → `add_membership` (documented
  `MEMBERSHIP_ADDED` ScoreEvent + fan-out → **profile Timeline** of every affected
  user) → set `CollectionFilm.added_via_campaign=True` + `added_via_campaign_ref` →
  **clear `Film.orphaned_via_campaign`** if it was set → clear the film from any
  exclusions so it re-enters scoring/counts.
- **Remove/Replace:** if the removal will orphan the film, **set
  `orphaned_via_campaign=True` first**, then `remove_membership` — so the single
  fan-out captures the *full* score drop (the √membership loss **and** the `base_z`
  loss, see §8). Never delete the film.
- Status → `ENACTED`; create `CampaignNotification(approved)` for **creator + all
  current voters**.
- **Atomicity / C2:** `sync_film` (network) runs before the DB transaction; track
  `created`. On enact failure, if we created a Film that ended up unattached,
  delete that just-created film (it has no ratings yet) so no unflagged orphan
  leaks. Everything else stays `PASSED` for the cron/manual retry, and pushes to
  `InfraNotification`.

## 8. Orphan handling + the scoring exclusion (the critical fix)

The scorer values **every** `Film` at ≥ `base_z` regardless of membership
(`scoring/scoring.py`: `film_ids = Film.objects.values_list("id")`; a 0-membership
film still gets `value = base_z`). So a *retained* orphan would permanently
over-score everyone who saw it and pollute `max_score` and All Films. Therefore:

- **`orphaned_via_campaign=True` films are excluded from the canon everywhere.**
  `catalog_index` / the value map / `max_score` / All Films / homepage rail + modal
  / `/canon` stats / profile watched-grid + counts + decade heatmap / leaderboard /
  search / TMDB-refresh jobs — **every place that pulls from or counts the films
  table must filter `orphaned_via_campaign=False`.** A full codebase sweep is part
  of this feature (Phase 2). Result: an orphaned film contributes **0** and appears
  **nowhere**, while its `Film` + `UserFilm` rows (ratings) are preserved and its PK
  stays reusable for re-add.
- **Timeline (both directions):** because the exclusion is in the value function,
  the removal's single fan-out shows the full negative delta on affected timelines;
  a re-add's fan-out shows the positive delta. Add of a brand-new film only touches
  the timelines of users who have actually seen it.
- **Nothing in the codebase deletes films — ever.** `prune_orphan_films` stops
  deleting; it becomes a **detector**. `delete_collection` stops pruning films.
  `remove_membership` already doesn't delete.
- **Integrity test / gate:** an orphan is only "OK" if `orphaned_via_campaign=True`.
  An **unflagged** orphan (e.g. from an admin `delete_collection`) is surfaced as an
  **alert** for review — `tests/test_prune_orphans.py` and the `/deploy` gate are
  updated to this rule (flagged orphans pass; unflagged orphans fail/alert). Admin
  collection-deletes intentionally leave unflagged orphans so you're alerted.
  *(Follow-up: an admin way to clear such an alert — re-add to a collection, or a
  manual "retire" toggle — since we never delete.)*

## 9. Persistent ("sticky") toasts

New `.toast--sticky` variant (no auto-dismiss, an **X** to close; multiple stack).
User-targeted, works on any page:
- A lightweight **indexed poll endpoint** returns the current user's unacknowledged
  `CampaignNotification`s (index on `user, acknowledged_at`). NOT a per-page context
  processor. `base.html` JS shows each as a sticky toast; the **X** hits an ack
  endpoint (sets `acknowledged_at`).
- **Approved** → creator + every current voter. **Expired** → creator only.
  **Validation accepted/rejected** → creator only.
- Offline users see it next load (persisted per-user). A voter who **unvotes while
  VOTING** is correctly excluded (approved notifications are built from the current
  votes at enact time, and unvote is frozen once `PASSED`).

## 10. Background jobs (management commands, Heroku Scheduler)

- **`expire_campaigns`** — `VOTING` past deadline & under threshold → `EXPIRED` +
  `CampaignNotification(expired)` to creator. Idempotent, daily.
- **`enact_passed_campaigns`** — safety-net reaper for `PASSED` not yet enacted.
- **`reap_stalled_campaign_validations`** — retries stalled `VALIDATING` jobs
  (filters `CAMPAIGN_VALIDATION`).

## 11. Docs & Guide

- **CLAUDE.md**: a new "Campaigns" section (lifecycle, limits + enforcement,
  validation/voting/enactment, decoration + orphan-exclusion fields, notification/
  toast system, jobs); rewrite the "no orphans" section to the flagged-exclusion
  rule; note "nothing deletes films"; update the apps list.
- **Guide** (`ops.Faq`, permalinked, CineBrats voice): a Q/A set — *"How do
  campaigns to change a Collection work?"* — types, the 1-per-user / 3-per-collection
  limits, AI validation, votes-in-window, comments, approval/expiry, and that
  removed films are retired (not erased) so ratings are never lost.

## 12. Tests (pytest; scoring gets the deepest coverage)

- **Constraints:** 1-per-user blocks a 2nd active; 3-per-collection blocks a 4th
  (locked check); duplicate remove/add blocked; vote uniqueness; comment length.
- **Validation job:** accept→VOTING (+window/threshold snapshot); reject→
  VALIDATION_REJECTED; failure→InfraNotification + stays VALIDATING (LLM mocked).
- **Voting:** vote/unvote, for-only, creator can't vote, comment persists; Nth vote
  → PASSED → enact.
- **Enactment × scoring (crown jewel):** add → membership + `MEMBERSHIP_ADDED`
  timeline delta for seen-users; remove → `MEMBERSHIP_REMOVED`; replace → both;
  orphan retained + flagged + excluded (0 points, gone from max_score/All
  Films/counts), ratings preserved; **re-add reuses same PK + clears flag +
  restores points**; a retained orphan never inflates the scorer/leaderboard.
- **Orphan gate:** updated `test_prune_orphans` (flagged survives + isn't deleted;
  unflagged alerts; nothing is ever deleted).
- **Notifications:** approved→creator+voters; expired→creator; ack clears; poll
  returns only unacked; unvote-before-enact excluded.
- **Jobs:** `expire_campaigns`, `enact_passed_campaigns`, validation reaper.
- **Access/UI smoke:** `/c/<slug>/` section renders; limits disable the create button.

## 13. Build order

1. **Schema + constraints + admin + migrations.**
2. **Orphan exclusion sweep** (Film flag semantics, scoring/index exclusion,
   every count/surface, `prune_orphan_films` → detector, `delete_collection` stops
   pruning, `test_prune_orphans` + deploy gate, CLAUDE.md no-orphans rewrite) + tests.
3. **Enactment upgrade** (decoration, orphan-flag ordering, re-add clears flag,
   idempotent + row-locked) + background enact + safety-net + scoring tests.
4. **Validation job** (+ prompt seed + Orchestration kind + dedicated reaper).
5. **Create-flow UI** + limits UI + duplicate-target guard.
6. **Voting UI** + comments (live counter) + threshold hook.
7. **Notification / sticky-toast system.**
8. **Expiry job.**
9. **Docs + Guide + integration tests.**

## 14. Decisions (resolved)

- Orphans: **keep-and-exclude** (never delete films); removal/add both hit the
  Timeline.
- `Campaign.collection` → **CASCADE**.
- Collisions: **create-time guard + 2 partial-unique constraints**; **no
  `SUPERSEDED`** (idempotent enact converges for the rare admin-edit case).
- 3-per-collection: **app-level row-locked check** (no trigger).
- Flag name: **`orphaned_via_campaign`**.
- `delete_collection` orphans: **left unflagged on purpose** so the integrity test
  alerts.
- `/c/<slug>/`: active campaigns on the page; **terminal ones in a modal**.
- `CollectionFilm` decoration: **boolean + loose campaign id**.
- Removed films: **hidden everywhere** (all counts/surfaces).
- Auto-enact: **yes** (admin Enact = manual override).

## 15. Reminders logged for later (not in this build)

- **Community / editorial votes:** expose **who** cast each vote.
- **Settings page:** (a) every **campaign** vote a user cast + each campaign's state;
  (b) a separate panel for every **editorial** vote cast + its result.
- **Settings "My Campaigns":** proposer's own campaigns + status.
- **Clear an unflagged-orphan alert:** an admin re-add or "retire" action.
