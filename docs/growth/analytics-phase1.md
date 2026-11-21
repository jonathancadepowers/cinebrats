# In-house measurement layer, phase 1: identity, two tables, ingestion

Approved by Jonathan 21 Nov 2026 as the primary focus. Replaces Umami; phase 2
(admin views, then Umami removal after a two-week overlap) follows a separate spec
once phase 1 is on prod and its counts check out against Umami's dashboard.

Goal of phase 1: every anonymous page view and every product event lands in our
Postgres with an anonymous visitor id, and a sign-up links that id to the User,
so a person's pre- and post-sign-up activity is one record. Nothing user-facing
changes. Umami keeps running untouched during this phase.

## 1. The app

New Django app `analytics` (models, middleware, one endpoint, one management
command, admin.py registrations, tests). Nothing else imports from it except
`base.html` (the script) and `settings.py` (middleware). It imports from
`accounts` only for `AUTH_USER_MODEL`.

## 2. Identity: the visitor cookie

- Cookie `cb_vid`. Value: a random 128-bit id, base32 or hex (not signed, not a
  session key; it carries nothing to tamper with). 365-day max-age, HttpOnly,
  SameSite=Lax, Secure in prod, path `/`.
- Set by middleware on any HTML `GET` response that lacks it, authenticated or
  not. Never rotated or overwritten. Not set on `/static`, `/media`, `/admin`,
  `/.well-known`, robots, sitemap, the Search Console file, `/stats/`, or any
  non-HTML response.
- Honour the existing `cb_notrack` cookie: when present, set nothing and record
  nothing (same semantics as the Umami suppression; Jonathan's own devices).
- Reuse from `wip/signup-attribution`: the first-touch logic (referrer host,
  landing path, campaign, device class) moves onto the Visitor row below instead
  of a second cookie. Drop `cb_src` and migration `accounts/0059`.

## 3. Tables

All timestamps UTC via `timezone.now()`; every FK to the user is to
`AUTH_USER_MODEL` by id.

**`analytics.Visitor`** — one row per `cb_vid`, created on the first page view.
- `vid` (char 32, unique, indexed) · `first_seen_at` · `last_seen_at`
- first touch, written once and never updated: `first_referrer` (host only, ≤100),
  `first_landing` (path only, ≤200), `first_campaign` (≤40, the `ref` /
  utm normalisation Dev already wrote), `first_device` (`handheld`/`desktop`),
  `first_country` (2 chars from `CF-IPCountry`, blank if absent)
- `user` FK nullable, `SET_NULL`, `linked_at` nullable. Written once at sign-up
  (see §6). Many Visitors may point at one User (phone and laptop); a Visitor
  points at one User only.
- `is_bot` boolean, default False (see §5).
- `network_hash` (char 64): SHA-256 of the client's /24 (IPv4) or /48 (IPv6) plus
  `SECRET_KEY`, taken from `CF-Connecting-IP` first, else `X-Forwarded-For`,
  reusing `accounts.magiclink`'s address reader (lift it into a shared helper).
  Never the address itself.

**`analytics.PageView`**
- `visitor` FK CASCADE · `at` (indexed) · `path` (≤200, no query string) ·
  `query_keys` (JSON list of parameter NAMES only; values are dropped except
  `ref` and `utm_*`, which land in `campaign` ≤40) · `referrer_host` (≤100) ·
  `device` · `country` · `user` FK nullable SET_NULL (the signed-in member at the
  time, so post-sign-up views are attributable without the join) ·
  `status` (int) · `is_bot`.
- Index on `(visitor, at)` and `(path, at)`.

**`analytics.Event`**
- `visitor` FK CASCADE · `at` (indexed) · `name` (≤60, `[a-z0-9_-]`) · `props`
  JSON (≤2 KB, validated as a flat object of string/number/bool) · `path` ·
  `user` FK nullable SET_NULL · `is_bot`.
- Index on `(name, at)` and `(visitor, at)`.

Retention: a daily management command `prune_analytics` deletes PageView and
Event rows older than 400 days and Visitors with no rows and no user older than
400 days. Idempotent; Heroku Scheduler, like the other jobs; `ops.Log` row per run.

## 4. Ingestion

**Page views are recorded server-side** in the middleware, on the HTML `GET`
response (status 200 or 404 only; redirects and non-HTML are skipped). A page
view is written for members too. One insert per request on the request thread;
measure it, and if it shows in response times switch to a `transaction.on_commit`
or thread write. No JS is involved, so a no-script visitor and a bot are counted,
which is the point of §5.

**Events are recorded by `POST /a/e/`** (name `analytics_event`, public, CSRF
exempt, in `PUBLIC_URL_NAMES`, exempt from the returning-member redirect), body
`{"n": name, "p": props, "u": location.pathname}`, answered `204`. Visitor comes
from the `cb_vid` cookie; a request with no cookie is dropped (204, nothing
written). Rate-limit 60/minute per visitor (cache). Reject a name not matching
`[a-z0-9_-]{1,60}`.

**`window.cbTrack(name, props)` in `partials/_analytics.html` posts to that
endpoint** via `navigator.sendBeacon` (fallback `fetch` with `keepalive`), AND
still calls `umami.track` while Umami is loaded. The 14 existing `cbTrack` call
sites change nothing.

**The 36 `data-umami-event` attributes** become our click tracking: one delegated
document click listener in the same partial reads `data-umami-event` (keep the
attribute name for now; rename to `data-cb-event` in phase 2 when Umami goes)
and calls `cbTrack` with it. Umami's own auto-tracking of those attributes keeps
running in parallel.

**New events, the sign-up wizard (`templates/onboarding.html`).** Fire through
`cbTrack`, props `{step: "taste"|"top_ten"|"letterboxd"|"signup"}`:
`wizard_step_shown`, `wizard_step_completed`, `wizard_step_skipped`, and
`wizard_signup_click` with `{provider: "google"|"apple"|"email"}`. Today we
cannot say which of the four steps loses people; after this we can.

**Member pageviews carry the user id** (middleware reads `request.user`), so
`signed_up` (already fired once via `accounts/signals.py`) and `member_view` are
not needed as events for attribution; keep `signed_up` firing since Umami still
reads it during the overlap.

## 5. Bot filtering at write time

`is_bot = True` on Visitor, PageView and Event when any of: the user agent
matches a maintained list (`analytics/bots.py`: common crawlers, HeadlessChrome,
python-requests, curl, empty UA; a module-level tuple, no library); the request
carries no `Accept-Language`; or the visitor's `network_hash` has produced more
than 300 page views in an hour (cache counter). Rows are still written (so the
daily report can show bot volume and so a misclassified human can be recovered)
but every phase 2 view and every query I run excludes `is_bot=True` by default.
The magic-link bot's user agent (Chrome/124 with no language header) must be
caught by this; add it as a test case.

## 6. Linking a sign-up to its visitor

Reuse the single `user_signed_up` receiver from `wip/signup-attribution`
(Google, Apple and the email link all fire it). It reads `cb_vid` from the
request, finds the Visitor, and if `visitor.user` is null sets `user` and
`linked_at`. It never relinks. The magic link finished in another browser links
whatever visitor that browser has (possibly brand new), which is the honest
answer. Also on every authenticated page view, if the request's Visitor has
`user` null and `request.user` is authenticated, link it then (a member's second
device). Never link to a different user than the one already set.

## 7. Privacy copy

Guide entry "privacy" (the one `ops/0081` last refreshed; START FROM PROD's text,
per the CLAUDE.md rule) gets its analytics bullet reworded: we count page views
and feature use ourselves, with one first-party cookie (`cb_vid`) holding a
random id and no personal data, kept a year, never shared; the Umami sentence
stays until phase 2 removes it. No consent banner (Jonathan's default; the cookie
is the site's own strictly-necessary measurement). The `/guide/` wording change is
a data migration; mention it in the PR so Jonathan can read it.

## 8. Settings, checks, manifest

`ANALYTICS_ENABLED` setting (env, default on; tests may turn it off), middleware
added after `AuthenticationMiddleware`. Register the new models in Django admin
(read-only list displays, `vid` searchable). Nothing in `ops/config_manifest.py`
(no seeded config). `prune_analytics` joins `siteadmin._JOB_APPS` so the Jobs
page lists it.

## 9. Tests (the suite's rules apply: factories, no network, frozen time)

- Cookie set once on the first HTML GET, never overwritten, not set on the
  excluded paths or when `cb_notrack` is present.
- PageView written for anon and member GETs with the right fields; not for
  redirects, JSON, static.
- Query values never stored except ref/utm; `?email=x@y` leaves no trace.
- Event endpoint: valid write, bad name rejected, no cookie → 204 and nothing
  written, props over 2 KB rejected, rate limit.
- Visitor first-touch fields written once; `ref` normalisation cases carried
  over from `tests/test_signup_attribution.py`.
- Sign-up linking on all three paths, including the other-browser email case;
  second-device linking; never relinks.
- Bot rules, including the Chrome/124-no-language case.
- `prune_analytics` idempotent and leaves linked visitors alone.
- Mobile: no UI in this phase.

## 10. Rollout

One deploy. Umami stays. After release I'll compare daily page views and
visitors for a week against the Umami dashboard (both exclude Jonathan's devices
through `cb_notrack`) and report. Phase 2 spec (four admin views, Umami removal,
`notify_new_visitors` retired, the 11,549 alert rows cleared) comes after that.

Commit messages and code comments: never "Claude", "Anthropic" or "AI".

## Agreed deviations (Dev, 21 Nov)
- The delegated `data-umami-event` listener posts only to our endpoint; Umami's own auto-tracking of the attribute already counts the click, so a second `umami.track` would double it during the overlap.
- The token segment of `/accounts/email/verify/<token>/` is redacted in stored paths (it is a live sign-in credential). Any other path that carries a credential or one-time token gets the same treatment.
