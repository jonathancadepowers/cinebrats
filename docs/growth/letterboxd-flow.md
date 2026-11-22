# The Letterboxd flow: sync, goals on accept, the landing page, two emails

Approved by Jonathan 21 Nov 2026. This is the first proactive growth build.
The premise, from the data: 17 of 22 members logged on one day and never came
back, because CineBrats asks them to log films a second time in a second place.
The fix is to make the score keep itself current from Letterboxd, give every
member three goals they only have to accept, and tell them when their own
record changes. Then send people to it.

Five pieces, built in this order, each its own release so the growth session
can QA each on prod before the next. The growth session tests the whole flow
in a browser as a brand-new user, with Jonathan's Letterboxd account, and the
two emails through Resend; expect iteration after each piece.

Standing rules apply: identity by `User.id`; mobile pass on every surface;
`TrackerEvent.emit` at each new user action; tests per piece; no help text
unless specified here; commit messages never mention Claude/Anthropic/AI; and
every new user-facing action fires a `cbTrack` event so the funnel shows it.

---

## 1. Letterboxd sync (`accounts/letterboxd_sync.py`, job `sync_letterboxd`)

**What:** a member connects their Letterboxd username once; every film they
log on Letterboxd afterwards is logged on CineBrats on its own.

**Source:** Letterboxd's public per-member RSS feed,
`https://letterboxd.com/<username>/rss/`. It lists the member's most recent
diary entries (about 50), each carrying the film title and year, the TMDB id
(`tmdb:movieId`), the member's rating (`letterboxd:memberRating`, 0.5–5), the
watched date (`letterboxd:watchedDate`) and a rewatch flag. Read it with the
standard library (`urllib` + `xml.etree`), one GET per member per run, a
descriptive User-Agent naming cinebrats.com, and a 15 s timeout. **Respect the
feed as a feed:** poll each member at most once a day, never scrape any other
Letterboxd page, and stop polling a member whose feed 404s three runs running
(mark the connection `broken` and show it on /settings). This is the one
Letterboxd surface we touch, and the whole feature depends on staying polite.

**Model:** `accounts.LetterboxdConnection` — `user` OneToOne, `username`
(lowercased, ≤60, `[a-z0-9_]`), `connected_at`, `last_synced_at`,
`last_entry_at` (the newest `watchedDate`/pubDate applied), `status`
(`active` / `broken` / `paused`), `last_error` (≤200), `films_synced` (int).

**Connect:** on /settings → Letterboxd card (next to the import), a username
field + Connect. On submit, fetch the feed once synchronously to validate (a
404 or a feed with no items → "We can't find that Letterboxd account"), save,
and run the first sync inline. Also offered, through the same endpoint, on the
`/letterboxd/?welcome=1` page right after a sign-up from the landing page
(piece 3). Disconnect = delete the row.

**Sync rules (each run, per member):**
- Entries newer than `last_entry_at` only. First sync applies everything in
  the feed that is not already logged.
- Resolve the film by `tmdb:movieId` through `catalog.tmdb.sync_film` (one
  stable pk; a film we hold costs no call). No TMDB id → `resolve_film(title,
  year)` as the import does; unresolved → skipped and counted.
- Log through `scoring.mutations.log_film` with the watched date and the
  rating converted by the member's import `rating_map` if they set one, else
  the default map (`normalize_rating_map`). Already logged → treat like the
  import's `_merge_existing`: a newer rating updates, nothing else moves.
- Never unlog, never touch Tracks, never write for a paused/broken row.
- Each applied entry: the ordinary `log_film` path (so it scores, writes the
  ledger and fires webhooks exactly as a hand-logged film), plus
  `TrackerEvent.emit(... source="letterboxd_synced" ...)` and a record for
  piece 5 (below). Keep the set of films synced in a run on the connection
  (`last_run_film_ids` JSON) for the notification to read.

**Job:** `sync_letterboxd` on Heroku Scheduler **hourly**, working through
members whose `last_synced_at` is older than 23 hours, oldest first, capped at
200 per run, each in its own transaction, 0.5 s between fetches. Idempotent.
`ops.Log` row per run; a run with more than 20% failed fetches pushes one
`InfraNotification`. With no arguments it runs for real (it is cheap); keep a
`--user <id>` for one member and `--dry-run`.

**Events:** `letterboxd_connected`, `letterboxd_disconnected` (cbTrack);
`letterboxd_synced` per film (TrackerEvent, grouped as "Your Letterboxd").

**Guide:** add one Q&A, in the voice: "Can CineBrats stay in sync with my
Letterboxd?" — what it reads (your public diary feed), how often (daily),
what it never does (nothing is written to Letterboxd; a private Letterboxd
account has no public feed, so sync needs a public one).

---

## 2. Goals on accept (`accounts/goal_suggestions.py`)

**What:** a member never builds goals from scratch. We propose three and one
film; they accept with one tap, or swap any one.

**The three, computed, no LLM for the first two:**
1. **Low-hanging #1 and #2:** every collection the member has started but not
   finished, ranked by: fewest films left (`points_to_finish` and
   `len(coll_films − seen)`), then by the member's average rating of the
   films they HAVE seen in it (higher is better), then by points to finish
   (higher is better). Exclude collections already a goal, the spine and
   "Beyond 250" (`_EXCLUDED_REC_SLUGS` logic), and any with more than 8 films
   left. Take the top two, from two different Lenses when possible.
2. **Stretch:** `ai.pairing.recommend_goal_for_user` as it stands, but with the
   candidate pool restricted to collections where the member has seen at most
   2 films, and its reason shown. If the model fails, fall back to the
   highest-points-to-finish collection they have not started. The existing
   `ai_uses_per_day` limit applies to the model call only.
3. **Watch this next:** the highest-value unseen film in goal 1 (ties: oldest
   release first). Shown with its Watch Guide link (`/f/<tmdb_id>/` drill-in
   for a member) and its watch link (`Film.watch_url`).

**Where it appears:**
- A new panel, `partials/_goal_offer.html`: three cards (name, Lens, "N films
  left", the reason for the stretch one), each with Accept / Swap (swap pulls
  the next candidate of the same kind), one "Accept all" button, and the
  film card beneath with Read the guide / Where to watch.
- Shown: (a) at the end of the wizard, replacing the current "set goals
  later" nudge; (b) on the member page's Canon tab, Goals box, whenever the
  member has fewer than 3 goals; (c) at the end of a Letterboxd import and of
  the first sync (the moment the score has just changed). Never shown to a
  member with 3 goals.
- Accepting writes `Goal` rows through the existing goal view (cap of 3,
  fixed slots); `TrackerEvent` and `cbTrack` (`goal_offer_shown`,
  `goal_accepted {kind}`, `goal_swapped {kind}`, `goal_accept_all`).

**Suggestion endpoint:** `GET /goals/suggest/` (member-only JSON) returns the
three + the film; `POST /goals/suggest/swap/` with `{kind}` returns the next.
Cache the computed candidates per member for an hour so Swap is instant.

---

## 3. The landing page `/letterboxd/` (`catalog.views.letterboxd_landing`)

**What:** the page every outreach link points at, built for one visitor: a
person who already keeps a Letterboxd log. Public, in `PUBLIC_URL_NAMES`,
exempt from the returning-member redirect, its own SEO (title "See Your
Cinephilia Score From Your Letterboxd · CineBrats", description, canonical,
share image), in the sitemap.

**The page's design and copy were redone on 22 Nov 2026 and now follow
`docs/growth/letterboxd-landing-redesign.md`; the components and what they do
are as listed here. Structure, top to bottom:**
1. Headline: "How much of the film canon have you seen?" Sub: "Bring your
   Letterboxd over. CineBrats scores it against 1,109 essential films, keeps
   the score current as you log, and shows you what to watch next."
2. One way in: **Upload your Letterboxd export** (the existing pending-import
   stash, reused as the wizard does, with the two-line how-to-export note the
   wizard already has), with the projected score shown once it is read.
   *Changed 21 Nov 2026:* the page used to offer **Connect your username**
   beside it. Removed, because the diary feed carries only the last ~50
   entries, so its "N in the canon, worth X points" undersold everyone (a
   cinephile with 2,000 films saw a tiny number), and a low number on the
   landing page is worse than none. Its endpoint (`letterboxd_guest_connect`),
   the 10/hour cap, `stash_username`/`carry_username` and the
   `letterboxd_landing_connect` event are gone. Nothing fills
   `PendingLetterboxdImport.sync_username` any more; the column and
   `claim_pending`'s connect stay for rows parked before the change (they live
   14 days).
3. A real member's share card as the example (Jonathan's, by consent, or the
   growth-team's), with no caption (the "Your score, in sixty seconds" line
   beneath it was removed on 21 Nov 2026).
4. Three one-line facts with icons: Score (what it is, one sentence), Goals
   (we suggest three, you accept), Guides (one for every film in the canon).
5. The sign-in buttons (Google / Apple / email), reusing `_email_signin.html`,
   and the Terms & Privacy line. After sign-in, at `/letterboxd/?welcome=1`:
   the stash is claimed first (a claim that does not take is said on the page,
   with Try again; `letterboxd_welcome_claim {ok}`) and the import runs, the
   top bar rolling to the real score when it finishes; then, unless the member is
   already connected, one quiet step — "Keep it in sync? Enter your Letterboxd
   username and every film you log there lands here on its own." — with a
   field, Connect and Skip. Connect posts to the /settings connect
   (`letterboxd_connect`, first sync inline from the feed); with the whole
   history already imported it only adds. Then the goal offer (piece 2) shows
   and the member lands on their page's Canon tab.

Mobile first: 16 px inputs, the card scales, the welcome step's field and
button stack. Every inbound `?ref=` is already recorded by the analytics app;
the page itself fires `letterboxd_landing_view` and `letterboxd_landing_upload
{ok}`; the welcome step fires `letterboxd_welcome_connect {ok}` and
`letterboxd_welcome_connect_skip`.

---

## 4. The goals email, every two weeks (`accounts/mail_goals.py`, job `send_goal_emails`)

**What:** one email every 14 days to each member with at least one goal and an
email address: their goals and three specific films to watch next.

**Content, plain HTML, one column, no images except the film stills we have
(`backdrop_row[0]` of each film, or none):**
- Subject: "Three films for the next two weeks" (A), or "You're N films from
  finishing <Collection>" when a goal has ≤3 left (B).
- Greeting by username. One line: score now and change since the last email.
- Each goal: name, "N of M seen", a thin progress bar.
- Three films: the highest-value unseen film from each goal (or from the top
  goal when fewer than three goals), each with title (year), director, one
  sentence from its Watch Guide's first Case claim, **Read the guide** (public
  `/f/<tmdb_id>/`, which redirects a member to their drill-in) and **Where to
  watch** (`Film.watch_url`).
- Footer: "You get this every two weeks because you set goals on CineBrats."
  **Unsubscribe** (one click, signed token, no login, `/email/unsubscribe/
  <token>/`) and a link to /settings.
- Every link carries `?ref=email-goals`.

**Rules:** `User.email_opt_out` (new boolean, default False) and the
unsubscribe link; a member with no goals gets nothing; a member with no
unseen film in any goal gets subject B's cousin "You finished everything"
once, then nothing until they set a new goal; never more than one email per
member per 13 days (`User.goal_email_sent_at`); sends between 14:00 and
15:00 UTC on the member's 14-day anniversary of their last send (or of
connecting/importing for the first). `ops.Log` per run; a send failure is
logged and retried next run, never a 500. Job on Heroku Scheduler daily.
`TrackerEvent` "We sent you three films" with the three titles. cbTrack on
the landing side comes free from `?ref=`.

---

## 5. The score-moved notification (`accounts/mail_sync.py`, part of `sync_letterboxd`)

**What:** when a sync logs films the member did not log here themselves and
the score rose, one email, at most once a day, after the run.

- Subject: "Your score went up: <+N.NN>" (`fmt_points`).
- Body: the films the sync logged (title, year, points each), new score,
  any goal that moved ("Tarkovsky: 1 film to go") or completed (with the
  badge image link), and ONE suggested next film from the top goal with its
  guide link. Footer as above; the same `email_opt_out` governs it; every link
  `?ref=email-sync`.
- Sent only when the run applied ≥1 film and the delta > 0; batched per
  member per run; never when the member logged the film on CineBrats first
  (then it was a merge, not news).
- Also an in-site toast on the member's next visit ("Synced 3 films from
  Letterboxd. +4.12."), using the campaign-toast machinery, acknowledged on
  dismiss.

---

## QA the growth session will run on prod after each release
1. Fresh browser, `/letterboxd/?ref=qa-flow`, upload an export → sign in with
   a new email → import lands, "Keep it in sync?" shows: connect by username
   (Jonathan's account, with his consent) → goal offer shows, accept all →
   member page shows score, three goals, the film.
2. Log a film on Letterboxd, run `sync_letterboxd --user`, confirm the film
   is logged here with its date and rating, the score moved, the Tracker row
   exists, the notification email arrived (Resend), the toast shows.
3. Trigger `send_goal_emails` for the test member; check content, links,
   `?ref=`, unsubscribe works and stops both emails.
4. Funnel page shows every step; Visitors page shows `qa-flow`.
5. Phone pass on the landing page, the goal offer and both emails (Mail on
   iOS).
