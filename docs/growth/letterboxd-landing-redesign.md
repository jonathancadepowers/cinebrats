# /letterboxd/ — design and copy brief (level-up, function unchanged)

Owner: Growth. Builder: Dev. Approved direction from Jonathan, 22 Nov 2026:
"I like the logic and concept and components; don't change the function of the
page, just level up the design and copy. Make it killer."

## What stays exactly as it is

The components and what they do: hero (h1 + sub) · the upload box (two steps,
one button, the stash endpoint, the result once the file is read, the token in
`cb_lb_token`) · the example share card (`letterboxd_example_member`) · the three
facts (Score / Goals / Guides) · the join panel (Google / Apple / email, the
legal line, `#join`) · SEO · events. Nothing is added to the server. The only
new data use is one the stash call ALREADY returns: `standing` (`pct`,
`max_score`, `matched`, `canon_total`).

## The idea the page sells

A Letterboxd member has a diary of a thousand films and no idea what it adds up
to. Letterboxd counts; CineBrats grades. The page is a dare with a number at the
end of it: drop the export in, get a Cinephilia Score in sixty seconds. Every
section exists to make that number feel worth sixty seconds.

Tone: the CineBrats voice. Confident, warm, concrete. No hedging, no feature
lists, nothing that reads as a pitch deck. Never a word against Letterboxd; the
contrast is "remembers" vs "measures", said once.

## Page, top to bottom

### 1. Hero (dark)

The top bar's black runs down into a dark hero (paper everywhere below), so the
page opens with the same weight as the brand mark. Centred type, Archivo 900 for
the headline (the page already loads it).

- Eyebrow chip, the `/canon/` chip style: **FOR LETTERBOXD MEMBERS**
- Headline (two lines on desktop):
  **You've logged everything.**
  **How much of it matters?**
- Sub (one sentence, max two lines on desktop): "Drop your Letterboxd export in.
  Sixty seconds later you have a Cinephilia Score: how much of the
  {{ film_count }}-film canon you've actually seen, what it's worth, and the
  three collections to finish next."

### 2. The upload card, overlapping the hero's bottom edge

The one door, pulled up into the hero so it is the first thing in the eye line
(a paper card with the hairline frame, square corners, breaking the dark/paper
edge by about a third of its height). Same two steps, same button, same input.

- Card heading: **Get your score**
- Steps, as today but tighter:
  1. **Export your data from Letterboxd.** One click on their site; it arrives
     as a .zip. (the existing link)
  2. **Drop the .zip here.** Your whole history comes over, lists included.
- Button (full width, the site's red): **Upload your export**
- Under the button, small and grey: "Read once, parked until you sign up. We
  never touch your Letterboxd account."

**The reveal (the moment the page is built for).** When the stash answers, the
steps and button give way to the result, in the same card:

- A big number in Archivo 900, counting up from 0 over ~1.2s (as the hub's score
  panel does; still under reduced motion): **27.59**
- Under it, one line: "Your Cinephilia Score · **12** of **1,109** canon films
  seen · **2%** of the max" (from `standing`).
- A thin bar at `pct`, the hub's `.hub-score` bar.
- Then the sentence that sends them on: "**{{ films }} films** read. Your score
  is parked. **Sign up to claim it** →" (the link to `#join`, which the page
  already scrolls to and marks ready).
- A quiet "Upload a different export" text link, as today.

A failed read keeps the card and shows the error line where the result would be.

### 3. "This is what you get" — the example card

Full-width figure as today, but framed: a one-line heading above it, **A real
member's card, from a real diary**, and a caption below naming nothing personal:
"Every member gets one. Download it, post it, send it to the friend who thinks
they've seen more than you." The card stays the link to that member's page.

### 4. The three facts, as three columns

Keep the three, make them a row of three equal columns (stacked on a phone), each
with its icon, a bold lead and ONE sentence:

- **Score.** One number for how much of the canon you've seen, weighted toward
  the films every list agrees on. Seven Samurai moves it more than a hidden gem.
- **Goals.** Three collections you're close to finishing, and the film to watch
  next. Accept with a tap; the score follows you as you log.
- **Guides.** One for every film in the canon: why it earns your evening and
  what to know first. No spoilers.

### 5. One line between two rules (the contrast, said once)

Centred, Archivo 900, the size of the hub's numbers band:
**Letterboxd remembers what you've seen. CineBrats tells you what it's worth.**

### 6. Join panel

Same three buttons, same legal line. Heading changes with state:
- Before an upload: **See your score** → **Your score is one sign-in away.**
  Sub: "Free. No password; sign in with Google, Apple or an email link."
- After an upload (`is-ready`): **Your 27.59 points are parked.** Sub: "Sign up
  to claim them. Your films, dates and lists come with you."

## Rules

- Mobile first (≤640px): hero type steps down, the upload card runs edge to
  edge with the 16px gutter, the three columns stack, the big number fits at
  375px. Check 375 and 320.
- Every number through `fmt_points` / `commas` (the stash already formats
  `score` and `max_score`; `pct` is an int).
- No help text beyond what is written here. No tooltips.
- Reduced motion: the count-up renders the final figure at once.
- Nothing above changes an endpoint, an event name, the token, or the welcome
  flow. `tests/test_letterboxd_landing.py` keeps passing with copy updates only.
- Copy here is final unless it breaks a width; say so rather than rewording.
