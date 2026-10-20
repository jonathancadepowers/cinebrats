"""Bring three Guide entries back in line with how the site actually works.

Three answers had drifted from the product:

* **Letterboxd import** still described a five-step flow that picked a rating
  mapping *before* uploading, called an undated film "backdated" (that flag is
  long gone — an undated film is simply one with no watch date), promised a
  `.csv` of skipped films that no longer exists, and stated flatly that an
  existing log is never overwritten. The flow is three steps now, every
  setting is chosen after the file is picked, and overwriting is a choice the
  member makes per kind — with a blank always filled, since that isn't a
  conflict.
* **The two dates** entry told members to open a film's modal one at a time to
  fix a watch date. The logger's Batch Edit mode does it for a whole selection.
* **Lens / Collection / Film** linked its three examples at `/canon/#<slug>`,
  an address the canon stopped recognising when the drill-in moved to
  `#/c/<slug>`; the `[[coll:]]` token resolves the live name and the right URL.
* **Privacy** didn't say that a member's ratings are sent to a model to produce
  Collection pairings and recommendations, and didn't mention that a profile is
  public unless its owner says otherwise.

Each answer is rewritten whole, keyed by slug, so dev and prod converge.
"""

from django.db import migrations

LETTERBOXD = "how-do-i-import-my-ratings-from-letterboxd"
WATCH_DATE = "when-did-i-watch-this"
PRIVACY = "what-data-does-cinebrats-collect-and-how-is-it-han"
LENS = "what-is-the-difference-between-a-lens-collection-a"
CREATOR = "stub-who-created-cinebrats"

LETTERBOXD_ANSWER = """Head to [Settings &rarr; Data Import](/settings/#data-import) &mdash; three steps that turn a Letterboxd export into logged films, watch dates and lists on CineBrats.

### 1. Export

Go to your [Letterboxd export page](https://letterboxd.com/user/exportdata/) and download your data &mdash; Letterboxd emails you a `.zip` file. That's the file you upload here; nothing else works.

### 2. Upload

Choose the `.zip`. Nothing starts yet &mdash; picking the file just unlocks the settings.

### 3. Settings

**Configure Import Settings** is where the import is decided, and starting it is the last thing you do there.

- **Map the ratings.** Letterboxd rates on a 0.5&ndash;5 star scale; CineBrats rates 0&ndash;1. Pick whichever of the three mappings sounds like how you actually rate &mdash; *I rate evenly*, *I rate generously*, or *I rate harshly*. Whichever you pick applies to every film in the import.
- **Choose what comes over.** Films, watch dates and lists are each their own switch, all on to begin with. Leave watch dates out and every film arrives as &ldquo;seen, but I don't remember when.&rdquo;
- **Choose which lists.** The lists in your export are read out and offered one by one, so you can bring three of them and leave the rest behind.
- **Say who wins a disagreement.** For ratings and for watch dates, separately: keep what's already on CineBrats, or let Letterboxd overwrite it. Keeping is the default &mdash; but keeping never means ignoring. A blank is filled either way: if you never rated a film here and your export knows what you gave it, that isn't a conflict, it's new information.

Then **Start Import**. A progress box counts the films imported, the ones already logged, the ones that came without a rating, the ones we couldn't match, and the Tracks created &mdash; and lands you on your Film Log when it's finished.

### What happens to each film

- A film you rated on Letterboxd is logged at the converted rating.
- A film you watched but never rated is still logged &mdash; just without one. You can rate it here any time.
- A film CineBrats can't match to a title in its catalog is counted as **Not found** and skipped.
- A film with no watch date on Letterboxd arrives here with no watch date, rather than pretending you watched it the day you imported. It still counts and still scores; it just has no place in a chronology, so it collects at the bottom of your Activity under *A Long Time Ago, Before Records Were Kept*.

### What happens to your lists

Every list you **created** on Letterboxd (not ones you only liked or saved) becomes its own CineBrats Track, holding the same films in the same order, on your [profile](/profile/) under the Tracks tab. Re-running an import later won't duplicate a list you've already brought over &mdash; it's matched by name and reused.

### A few limits

Only one import can run at a time. Your file has to be a real Letterboxd export (a `.zip` holding `diary.csv`, `ratings.csv`, or `watched.csv`) &mdash; anything else is turned away before the import starts, with a reason why. The archive is read and then discarded; what we keep is what was inside it. And Tracks have their own ceilings &mdash; 20 per member, 250 films in each &mdash; so a very long list, or a very long shelf of them, can stop short."""

WATCH_DATE_ANSWER = """Every film in your log carries two dates, and they answer different questions.

**The log date** is when you told CineBrats about the film. You can't change it, because it's a matter of record: it's the moment your Cinephilia Score moved. That's why your **Scoring Timeline** is ordered by log date — it's the history of your score, not of your viewing.

**The watch date** is the day you actually saw the film. It's yours to set, and it can be any day in the past. That's what your **Activity** diary is ordered by, because a diary of watching should be a chronology of watching.

For most films the two are the same day: you watch something, you log it, and you never think about this again. The interesting case is everything else — the hundreds of films you saw long before you ever found this site.

### Setting it

When you log a film from its modal, it assumes you watched it today. If you didn't, hit **change** and pick the day. There's also **I don't remember**, which is the honest answer for a film you know you've seen but couldn't date to save your life.

You can change it whenever you like: reopen any film you've logged, open the log panel, and set the date. Changing it moves the film around in your diary — it doesn't touch your score, because your score didn't change, only your record of when you watched.

Logging in bulk doesn't ask. The [logger](/logger/)'s batch grid is built for getting through a lot of films quickly, so it assumes today. Fixing that afterwards is what its **Batch Edit Films You've Already Seen** mode is for: every film you've logged is listed there with its date on the row, so you can correct one in a click — or tick a whole stack of them and set the same date on the lot.

### Films with no watch date

A film with no watch date still counts. It's still seen, it still scores, it still fills in a Collection. It simply has no place in a chronology, so instead of guessing, those films are collected at the bottom of your Activity under **A Long Time Ago, Before Records Were Kept**, listed alphabetically.

If you bring your history over from Letterboxd, your diary dates come with it — those become watch dates, unless you tell the import to leave dates out. A film Letterboxd only knew you'd rated, with no date attached, arrives with no watch date rather than pretending you watched it the day you imported."""

PRIVACY_ANSWER = """CineBrats collects as little as it can, and never sells your data.

### What we collect

- **Account basics.** When you sign in with [Google](https://www.google.com/) or [Apple](https://www.apple.com/), we receive your name and email address from them. You can also sign in with just your email: we send you a one-time link that expires in an hour, and store only your address and a scrambled copy of that link — never the link itself. Either way, CineBrats never sees or stores a password, because there isn't one.
- **Your activity on the site.** The films you log, the Collections you set as goals, and your profile details.
- **Anything you import.** If you bring your history over from [Letterboxd](https://letterboxd.com/), you upload an export file and we read your films, ratings and lists out of it. We keep what we read; the file itself is discarded once it's been read.
- **Basic technical data.** Your IP address and browser type, which our host and CDN process automatically to serve pages and keep the site secure.
- **Anonymous analytics.** We use [Umami](https://umami.is/), a privacy-first, cookieless analytics tool, to count page views and see which features get used. It doesn't track you across other sites and doesn't build an advertising profile.

### How we use the data we collect about you

Only to run the site: to sign you in, save your film logs and Cinephilia Score, show your profile, and understand in aggregate what's working. No advertising, no data brokering.

### Who it's shared with

We don't sell or rent your data. It's handled by the services that make CineBrats run — Google and Apple (sign-in), our hosting and CDN providers (delivery and security), and Umami (analytics). We also use Anthropic’s agentic coding tools to build and maintain our site, and Anthropic often accesses our database directly during this process.

### Where a model sees your ratings

Two features ask an AI model to read your taste: the pairing that matches you with Collections after you've rated ten films, and the Collection recommendations on the canon. Both send the model the titles you rated, the ratings you gave them, and your three taste answers — never your name, your email, or who you are. The model we use for this is Anthropic's, and it is used to answer the question and nothing else; your ratings are not sold, published, or used to advertise to you.

### What other people can see

Your profile is **public by default** — your Cinephilia Score, the films you've logged, your Collections and your Tracks can be seen by anyone with the link, which is the point of a profile worth sharing. If you'd rather it weren't, Settings → Privacy has a single switch that hides it from everyone but you.

### Cookies

We use a cookie to keep you signed in, and a second one to remember that this device belongs to a member, so a returning visitor lands somewhere sensible. You can switch that second one off under Settings → Nit Picky Stuff. We don't use advertising or tracking cookies — which is why you won't see a cookie-consent banner.

### Your rights

Contact us at hi@cinebrats.com to: ask what we hold about you; correct it; or delete your account and data at any time. Depending on where you live, you may have additional rights under laws like the GDPR or CCPA — we'll honor them.

### Children

CineBrats isn't directed at children under 13 (or under 16 in the EU and UK), and we don't knowingly collect their data.

*Last updated: October 2026.*"""

LENS_ANSWER = """Across CineBrats, three terms organize everything, from broadest to most specific:

- A **Lens** is our top level: the broadest way films are organized. There are currently three — Movements, Auteurs, and Lists — and each Lens contains many Collections.
- A **Collection** sits in the middle: it belongs to exactly one Lens and gathers many Films around a single, specific subject. A Collection is the level you *complete* by logging all of its films. Examples: [[coll:french-new-wave]], [[coll:mumblecore]], [[coll:elevated-horror]].
- A **Film** is the bottom level: a single movie. A Film belongs to one or many Collections and can sit in Collections across different Lenses. The number of Collections a Film belongs to is its *centrality*."""

CREATOR_ANSWER = """CineBrats was created by [Jonathan Powers](https://jpowers.io/). Hi, that's me. 👋

I first had the idea back in 2010, after watching the excellent documentary [Z Channel: A Magnificent Obsession](https://www.themoviedb.org/movie/56224-z-channel-a-magnificent-obsession). What struck me was that there was a whole world of films most people had never heard of, and a rich subculture built around them. But every time I tried to explore film history and level up my own literacy, I felt like I was stumbling around in the dark — unsure what to watch, or worse, lacking the context to make sense of an older or obscure film once I had.

Fifteen years later, I finally built this site. It's entirely a passion project, and I have no idea whether it will attract a single other regular user. If it doesn’t, that wouldn't be ideal, but I think it'll still have been worth the effort."""

NEW = {
    LETTERBOXD: LETTERBOXD_ANSWER,
    LENS: LENS_ANSWER,
    CREATOR: CREATOR_ANSWER,
    WATCH_DATE: WATCH_DATE_ANSWER,
    PRIVACY: PRIVACY_ANSWER,
}


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for slug, answer in NEW.items():
        Faq.objects.filter(slug=slug).update(answer=answer)


def backward(apps, schema_editor):
    """No-op: the previous wording described a flow that no longer exists, so
    restoring it would put a false answer back on a public page."""


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0080_faq_watch_date"),
    ]
    operations = [migrations.RunPython(forward, backward)]
