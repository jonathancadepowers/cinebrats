# In-house measurement layer, phase 2: the views, then Umami goes

Follows phase 1 (`docs/growth/analytics-phase1.md`, live in v362 on 21 Nov 2026).
Phase 2 has two halves that ship separately: **2a, the admin views**, as soon as
built; **2b, the removal of Umami**, no earlier than 5 Dec 2026 (two weeks of
overlap) and only after the growth session has signed off the cross-check.

Guardrail from Jonathan: a data layer and a few admin views, not a dashboard
product. Four views, each answering one question from the plan's metrics table,
and nothing more. No charting library; the small SVG bars the admin already
draws elsewhere, or plain tables.

## 2a. Four admin views

All under the existing **Analytics** section of the `/admin` nav (replace the
"Conversion" link, which is the Umami Visitors page, with these four). Staff
only, like every siteadmin page. Every query excludes `is_bot=True` rows and
excludes visitors whose `first_campaign` starts with `qa-` or equals
`deploy-check` (QA rows), with a single "include bots" toggle on each page.
Every date is a UTC day; show the range picker as 7 / 28 / 90 days / all.

**Shared filter, one place:** a `[data-toggle=me]` switch on every page that
drops Jonathan's own traffic. Jonathan's devices should carry `cb_notrack`, so
in principle nothing of his is recorded; the switch also excludes any visitor
linked to his user id (`jonathanpowers`) and the growth-team user, for the
devices he forgot. Implement as one helper, `analytics.queries.exclude_staff()`,
and use it everywhere: a visitor linked to any `is_staff` user is "us".

1. **Visitors** (`/admin/analytics/visitors/`, name `analytics_visitors`,
   reusing the URL name so old links land here). Per day in the range: distinct
   visitors, page views, new visitors (first_seen that day), sign-ups (visitors
   with `linked_at` that day whose user was created that day). One row per day,
   newest first, with the range totals above. Below it three small tables for
   the range: top referrer hosts, top campaigns, top landing paths, each with
   visitors and sign-ups per row (that pair is the attribution answer). Then
   top 20 paths by page views. Countries as one line (top five with counts).

2. **Funnel** (`/admin/analytics/funnel/`). The sign-up wizard as four steps:
   for the range, how many visitors fired `wizard_step_shown` for taste /
   top_ten / letterboxd / signup, how many `wizard_step_completed` and
   `_skipped` for each, how many `wizard_signup_click` by provider, how many
   actually signed up (linked visitors). Rendered as one row per step with
   shown → completed → skipped counts and the drop between steps as a
   percentage. Above it the two entry funnels, counted as distinct visitors:
   landed on `/` → reached taste; landed on any `/f/` or `/c/` or `/canon/`
   page → reached `/` → signed up.

3. **Cohorts** (`/admin/analytics/cohorts/`). Retention. Rows are sign-up
   weeks (UTC weeks, Monday start), from the first member to now, built from
   `accounts.User.date_joined`, NOT from analytics rows, so the 22 existing
   members are in it from day one. Columns are week 0, 1, 2 … 12 after
   sign-up; the cell is the count (and percentage of the cohort) of members
   who logged at least one film in that week, from `UserFilm.log_date`. A
   second grid underneath counts a member as active if they had any page view
   that week (analytics rows, so blank before 21 Nov 2026). Cells shade by
   percentage with one sequential colour; the number is always printed.

4. **Member timeline** (`/admin/analytics/member/<id>/`, linked from the Users
   list and from any user id shown on the other three pages). Everything we
   know about one member in one column, newest first: their visitors (device,
   first seen, first referrer/campaign/landing, country), then every page
   view and event with its timestamp, interleaved, paginated at 200. The
   pre-sign-up part of the story shows here too: the linked visitor's rows
   from before `linked_at` are what the person did before they made an
   account. Also a `/admin/analytics/visitor/<vid>/` page with the same
   layout for an unlinked visitor, reachable from the Visitors page's tables.

Mobile pass on all four (the admin is used from a phone). Tests: one per
page for the counts against factory-built rows, the bot and staff exclusions,
and that the Cohorts grid is right for a member who logged in week 0 and week
2 only.

## 2b. Remove Umami (not before 5 Dec 2026, on the growth session's sign-off)

In one release:
- `templates/partials/_analytics.html`: drop the Umami script tag and the
  `umami.track` call; `cbTrack` posts only to `/a/e/`. Rename
  `data-umami-event` to `data-cb-event` everywhere (36 attributes) and in the
  delegated listener; the tests that pin those attribute names follow.
- Delete `siteadmin/umami.py`, the Visitors/Conversion page and its two JSON
  endpoints (`analytics_visitors_data`, `analytics_session_activity`), their
  template `siteadmin/visitors.html`, and `tests/test_admin_visitors.py`.
- Delete `ops/management/commands/notify_new_visitors.py` and its test; remove
  it from Heroku Scheduler (Jonathan, dashboard). Then a one-off data migration
  or command that deletes the `ops.InfraNotification` rows with
  `source="notify_new_visitors"` (11,549 as of 21 Nov) so the Notifications
  badge is meaningful again.
- Remove `UMAMI_WEBSITE_ID`, `UMAMI_SRC`, `UMAMI_API_KEY`, `UMAMI_API_URL` from
  `settings.py`, `ops/checks.py`, `ops/config_manifest.py`,
  `catalog/context_processors.analytics` (keep the `just_signed_up` logic,
  which fires our own `signed_up` event), the Links page's Umami link, and the
  bandit/qlty allow-list entry for `siteadmin/umami.py`. Then `heroku
  config:unset` the four vars (Jonathan or a confirmed `heroku` command; never
  while an AI build is running).
- The `/admin → Cookies` page and `cb_notrack` stay: they now suppress our own
  recording.
- Guide privacy entry: a data migration starting from PROD's text that removes
  the Umami sentence, leaving the phase 1 wording.
- CLAUDE.md: replace the Umami sections (Analytics, In-admin analytics,
  Per-device opt-out) with the analytics app's rules.

## Sign-off criteria for 2b (the growth session checks these)
- For 14 consecutive days our daily non-bot visitor count is within 20% of
  Umami's dashboard figure for cinebrats.com (Umami counts a visitor per device
  per day; so do we, by distinct `vid` per day). Divergence above that is
  explained (bots we flag that Umami counts, or vice versa) before removal.
- Every one of the 14 `cbTrack` names and the 36 click attributes has at least
  one Event row, or is shown to be on a path nobody has reached.
- At least one real sign-up has a linked visitor with pre-sign-up page views.

## Follow-ups carried from phase 1 QA
- `bots.py`: flag requests for known probe paths (`/wp-login.php`, `/wp-admin`,
  `/xmlrpc.php`, any `.php`, `/.env`, `/.git`, `/phpmyadmin`, …).
- The `Accept: text/html` gate skips clients that do not ask for HTML rather
  than recording and flagging them; record-and-flag if cheap, else leave as a
  documented blind spot.
- `prune_analytics` daily Heroku Scheduler entry (Jonathan, dashboard; not
  urgent, nothing to prune for 400 days).

Commit messages and code comments: never "Claude", "Anthropic" or "AI".
