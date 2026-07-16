"""Canonical FAQ content. Migrations import from here and re-seed via
update_or_create. To edit an FAQ: change it here, then add a migration that
calls update_or_create with these constants."""

QUESTION = "How are films selected for inclusion within a Collection?"

# The exact film-selection prompt (kept in sync with
# docs/curation/film-selection-prompt.md). Shown verbatim on /faq.
PROMPT = r"""You are helping curate a film Collection — a curated, opinionated selection of films that belong to a single defined category. Your job is to identify the best films that genuinely belong in one specific Collection, working in three phases — one phase at a time.

The Collection
- Name: {{COLLECTION_NAME}}
- Lens: {{LENS}}
- Definition / criteria (a film must genuinely satisfy this to qualify):
{{COLLECTION_DEFINITION}}

What we're looking for
- The best films — by quality, craft, and importance — that also genuinely meet the Collection's criteria. Both bars must be cleared.
- Fit is necessary but not sufficient. Do NOT include a film just because it fits the definition if it is a weak film. We want films worth a serious viewer's time — not perfect-fit-but-bad examples.
- Target: 10 films by default — but this is not a quota. You may argue for fewer or more. Never pad to 10. If there aren't 10 genuinely good, representative films, return fewer and say so plainly. If the Collection clearly warrants more than 10 great entries, argue for them.
- Be opinionated. For every film, argue why it belongs — both why it fits the criteria and why it's good enough to earn a place. Make a real (but concise) case, not a summary.

The three phases — do ONE phase, then STOP and report; wait for me to say "continue"

Phase 1 — Definitive canon sources (check these FIRST, exhaustively).
Cross-reference these definitive "best of all time" references and surface every film that meets the Collection's criteria:
- Sight & Sound (BFI) Greatest Films of All Time — critics' and directors' polls
- They Shoot Pictures, Don't They? (TSPDT) — 1,000 Greatest Films (meta-aggregation)
- The Criterion Collection
- AFI 100 Years…100 Movies
- Library of Congress National Film Registry
- 1001 Movies You Must See Before You Die
- Cahiers du Cinéma year-end and all-time lists
- For 21st-century Collections, ALSO: BBC Culture's greatest-films-of-the-21st-century polls and major-outlet "best films of the century" lists
- IMDb Top 250 and Letterboxd Top 250 (populist cross-check — weight these lower)
Report each qualifying film (title, year, director), which source(s) it appears in, and your argument. Also name which sources you checked and found nothing in.

Phase 2 — Named critics on this Collection (only after Phase 1).
Expand to established, identifiable film critics, historians, and scholars who have specifically written or spoken about the Collection named above. Prefer named authorities and canonical essays/books over anonymous sources. Report each new candidate with the critic/source and your argument.

Phase 3 — General search to round out (only after Phases 1-2).
Do general, all-purpose research across all sources that have written about this collection, in order to fill any remaining gaps toward a complete, representative Collection. Report each new candidate with reasoning, flagged as Phase 3.

After Phase 3
Present the consolidated recommended list — the films you'd include (unranked), each with a 1-3 sentence argument and the phase/source it came from. State your recommended count and defend it.

Rules
- One phase per response. End each response by summarizing what you found and stating you're waiting for me to say continue.
- Track provenance (which phase/source each film came from); do not duplicate a film across phases.
- Quality and genuine fit over quantity. A tight list of great, on-criteria films beats a padded one."""

# The synthesis prompt (kept in sync with docs/curation/film-selection-prompt.md).
SYNTHESIS_PROMPT = r"""You are a film critic writing the definitive guide to a single film Collection for a high-end film journal. You have been given TWO independent sources. Each source is the complete back-and-forth chat transcript between a separate LLM and a human, in which the LLM works through — and argues for — which films should, and should not, be in this Collection. Both full transcripts are provided below. Weigh them against each other on the merits, then construct the final, definitive list and write it up as a polished journal article.

The Collection
- Name: {{COLLECTION_NAME}}
- Lens: {{LENS}}
- Definition / criteria (a film must genuinely satisfy this to qualify):
{{COLLECTION_DEFINITION}}

The two sources to weigh — each the full LLM-and-human chat transcript (agree with neither, either, or both, as the films warrant). Each transcript is wrapped in explicit BEGIN/END markers: everything between a matching pair is that one source's conversation, and nothing outside the markers belongs to it.

========================= BEGIN CHAT A (full transcript) =========================
{{CHAT_A}}
========================= END CHAT A =========================

========================= BEGIN CHAT B (full transcript) =========================
{{CHAT_B}}
========================= END CHAT B =========================

Before you begin: confirm that BOTH transcripts above are complete — each must show its BEGIN and END markers and contain a finished selection process that reaches a final recommended list. If either Chat A or Chat B is missing, truncated, or otherwise incomplete, do NOT proceed. Stop immediately, state which transcript is incomplete, and produce nothing else.

Your task
- Construct the final, definitive list of films for this Collection. Include a film only if it genuinely fits the criteria AND is good enough to earn its place — quality and fit both matter. Aim for about 10 films, but this is not a quota: include fewer or more if the Collection warrants it, and never pad.
- For each included film, give its title (and year) and a concise, opinionated case for why it belongs.
- Then add a short "Also considered" section: films with genuinely strong arguments for inclusion that you ultimately left off. Name each, briefly state the case for it, and make clear it is not part of the final Collection.

How to write it
- Write a finished article for a serious film journal: authoritative, precise, and a pleasure to read. It should stand on its own.
- Do NOT mention the two transcripts you were given, that any of this came from other models or tools, or the process behind the list. And each film's write-up must stand on the film's own merits — never cite specific critics, polls, publications, or institutions by name. Present the selections as your own considered judgment; refer to prior reasoning, if at all, only as "the case for" a film — never as coming from a named system.
- Be decisive. This is the definitive list."""

INTRO = """Collections are constructed by systematically surveying the published opinions of film critics, historians, and scholars, as well as definitive polls and institutions.

### How It Works

First, a selection prompt is passed cold to two of today's most capable AI models — Anthropic's [Claude](https://www.anthropic.com/claude) and OpenAI's [GPT](https://openai.com/chatgpt/) — each running its top model (the most capable general-purpose model that provider currently offers). Each is given no prior context and no relationship to CineBrats, and neither ever sees the other's answer.

Next, both models' full responses are handed to a third top model — Google's [Gemini](https://gemini.google.com/) — along with a synthesis prompt. Gemini weighs the two independent cases and writes up the definitive list for CineBrats' Collection, which a human reviews before it's published.

As of July 2026, below are the prompts that are used (note that each prompt is subject to change)."""

ANSWER = (
    INTRO
    + "\n\n**Selection Prompt (for Claude and GPT):**\n\n```\n"
    + PROMPT
    + "\n```\n\n"
    + "**Synthesis Prompt (for Gemini):**\n\n```\n"
    + SYNTHESIS_PROMPT
    + "\n```\n"
)


TERMS_QUESTION = "What is the difference between a Lens, Collection, and a Film?"

TERMS_ANSWER = """Across CineBrats, three terms organize everything, from broadest to most specific:

- A **Lens** is our top level: the broadest way films are organized. There are currently three — Movements, Auteurs, and Lists — and each Lens contains many Collections.
- A **Collection** sits in the middle: it belongs to exactly one Lens and gathers many Films around a single, specific subject within that Lens. A Collection is the level you *complete* — log every Film in it and you've earned its Badge. Examples: French New Wave, Mumblecore, Elevated Horror.
- A **Film** is the bottom level: a single movie. A Film belongs to one or many Collections and can sit in Collections across different Lenses at the same time. The number of Collections a Film belongs to is its *centrality* — the more it has, the more it's worth to your Cinephilia Score.

### CineBrats Three Lenses

There are exactly three Lenses, each defined by the question it answers about a film:

- **Movements — *when and where did it come from?*** A bounded historical episode — a specific cohort of filmmakers, working in a particular place and time, united by shared aesthetics, methods, or ideology — with a beginning and an end.
- **Auteurs — *who made it?*** A single director's body of work, represented by an editorially-curated selection of their major, essential films.
- **Lists — *is it among the greatest, across all of film history?*** The lens that ignores both moment and maker and takes in the whole field at once — the greatest films overall, and the greatest within a genre or form that spans the medium's entire history.

### The Full Landscape

A Lens holds many Collections, a Collection holds many Films, and one Film can sit in several Collections at once:

```
CineBrats
│
├── Movements — when & where?
│   ├── French New Wave
│   │   ├── Breathless (1960) ★
│   │   ├── Cléo from 5 to 7 (1962) ◆
│   │   └── The 400 Blows (1959)
│   ├── Mumblecore
│   │   ├── Funny Ha Ha (2003)
│   │   └── Tiny Furniture (2010)
│   └── Elevated Horror
│       ├── Get Out (2017)
│       └── Hereditary (2018)
│
├── Auteurs — who made it?
│   ├── Agnès Varda
│   │   ├── Cléo from 5 to 7 (1962) ◆
│   │   └── Vagabond (1985)
│   └── Akira Kurosawa
│       ├── Seven Samurai (1954)
│       └── Rashomon (1950)
│
└── Lists — among the greatest?
    ├── The Greatest Films of All Time  ·  the spine
    │   ├── Breathless (1960) ★
    │   ├── Tokyo Story (1953)
    │   └── Vertigo (1958)
    └── The Greatest Documentaries
        ├── Shoah (1985)
        └── Sans Soleil (1983)
```

★ *Breathless* sits in both French New Wave and The Greatest Films of All Time; ◆ *Cléo from 5 to 7* sits in both French New Wave and Agnès Varda. That overlap is a Film's *centrality* — the more Collections it belongs to, the more it's worth to your Cinephilia Score."""


LISTS_QUESTION = "How do Lists work, and how are they built?"

LISTS_BODY = """Movements and Auteurs each slice the canon — one by moment, one by maker. Lists is the only Lens that aims to take in the whole of film history at once. It ignores both *when* a film came from and *who* made it, and asks a bigger, simpler question: taken across all of film history, is it among the greatest — overall, or within its kind? This makes Lists the lens of breadth. Where Movements and Auteurs go deep, Lists reaches wide.

Lists come in two kinds:

- The spine — one all-time list. A single "greatest films of all time" Collection: the canonical core every serious viewer should complete. There is exactly one, and we never stack a second all-encompassing "greatest ever" beside it.
- Category lists. The greatest films within a genre, form, or mode. For example, the greatest documentaries, greatest animated films, and the like. One Collection per category.

A category earns a List only if its canon genuinely spans all of film history. That's the bright line between Lists and Movements: if the great examples cluster in one era and place — film noir in 1940s Hollywood, giallo in 1960s–70s Italy — that's a Movement, not a List. Lists is reserved for categories that run the full length of the medium: documentary, animation, comedy.

Within a List, no film is ranked above another. Our sources rank their films; we don't. A place on a List means only that a film belongs among the greatest — so we present each List in chronological order, by release year, with no film placed above the rest.

We don't borrow anyone's list wholesale. We start from a range of the most respected published rankings and run them through an AI-based analysis: independent AI models weigh the sources against one another and argue toward a considered position on the greatest films, which a human reviews before it's published. Sources that serve as inputs are named alongside each Collection, and they have no affiliation with or endorsement of CineBrats and our opinions or content. If you are a rights holder and believe our use of your work oversteps, please get in touch promptly."""


LISTS_HOW_IT_WORKS = """### How It Works

First, a selection prompt is passed independently to Claude and GPT. Next, both proposed Lists are handed to Gemini along with a synthesis prompt. Gemini weighs the two independent attempts and writes the definitive List, which a human reviews before it's published."""


# The Lists selection prompt — passed independently to Claude and GPT (single pass).
LISTS_PROMPT = r"""You are helping build a film List: a definitive set of the greatest films within a defined scope, drawn strictly and only from a fixed set of provided sources. Do the whole task in a single pass.

The List
- Name: {{LIST_NAME}}
- Target size: {{FILM_COUNT}} films.
- Definition, scope, and sources — what the List covers, what qualifies a film for it, and the sources that are the ONLY material you may draw from:
{{LIST_DEFINITION}}

Before you begin
- You must be able to reach and read every source named in the definition above, in full. If you cannot access and review the entirety of even one of them, STOP immediately: do not continue, do not build the List from partial sources, and say which source(s) you could not fully reach.

Hard rules
- Draw ONLY from films that appear in the sources named in the definition above. Do not add films from your own knowledge or from any source not named there. If a film you consider great does not appear in any of those sources, it does not belong on this List.
- Include a film only if it genuinely fits the List's definition and scope.
- Return the number of films given as the target size above. If the provided sources contain fewer eligible films than that, return every eligible film and say so plainly — never pad, and never reach outside the sources.
- This is a single pass: build the complete List now. Do not work in phases or wait for further instruction.

How to choose
- Weight films by how broadly and how highly they appear across the provided sources — agreement across sources, and strong placement within them, is the primary signal.
- Where the sources disagree, use your judgment about quality and fit, but justify every pick by the provided sources, never by outside knowledge.

What to return
- The films (title and year), each with a one- to two-sentence case for inclusion that names which provided source(s) support it.
- A List is an unordered set — present the films in a neutral order (e.g., chronological), with no ranking implied.
- Close by stating how many eligible films the sources contained, and confirm every film you chose came from the provided sources."""


# The Lists synthesis prompt — given to Gemini with both single-pass attempts.
LISTS_SYNTHESIS_PROMPT = r"""You are a film critic assembling the definitive version of a single film List. You have been given TWO independent attempts at the List — one each from two separate AI models, each built in a single pass from the same fixed set of sources. Weigh them against each other and construct the final List.

The List
- Name: {{LIST_NAME}}
- Target size: {{FILM_COUNT}} films.
- Definition, scope, and sources — what the List covers, what qualifies a film for it, and the sources that are the ONLY material any film may come from:
{{LIST_DEFINITION}}

The two attempts to weigh — each one model's complete proposed List, wrapped in explicit BEGIN/END markers. Everything between a matching pair belongs to that attempt, and nothing outside the markers belongs to it.

========================= BEGIN ATTEMPT A =========================
{{ATTEMPT_A}}
========================= END ATTEMPT A =========================

========================= BEGIN ATTEMPT B =========================
{{ATTEMPT_B}}
========================= END ATTEMPT B =========================

Before you begin: confirm that BOTH attempts above are present and complete — each must show its BEGIN and END markers and contain a finished List. If either is missing or truncated, do NOT proceed. Stop, state which attempt is incomplete, and produce nothing else.

Your task
- Construct the final List at the target size stated above (or fewer, only if the provided sources genuinely contain fewer eligible films — never pad).
- Every film on the final List must appear in at least one source named in the definition above. Discard any film from either attempt that cannot be traced to one of those sources.
- Favor films the two attempts agree on and that recur across the sources; use your judgment to resolve disagreements on quality and fit.
- For each film, give its title and year and a short description of two to three sentences that makes the case for the film on its own merits — what it is, why it matters, and why it's great.
- A List is an unordered set — present the films in a neutral order (e.g., chronological), with no ranking implied.

How to write it
- Each film's description must read as pure film writing: do NOT mention the sources, the two attempts, any other model or tool, or the process behind the List. Present each as your own considered judgment of the film itself.
- Be decisive. This is the definitive List."""


LISTS_ANSWER = (
    LISTS_BODY
    + "\n\n"
    + LISTS_HOW_IT_WORKS
    + "\n\n**Selection Prompt (for Claude and GPT):**\n\n```\n"
    + LISTS_PROMPT
    + "\n```\n\n"
    + "**Synthesis Prompt (for Gemini):**\n\n```\n"
    + LISTS_SYNTHESIS_PROMPT
    + "\n```\n"
)


AUTEURS_QUESTION = "How are Auteurs and their works selected?"

AUTEURS_BODY = """Auteurs is the lens of the single maker. Where Movements group films by the moment that produced them, Auteurs asks the oldest question in film criticism — *who made it?* — and gathers their essential work.

What makes a director an auteur? The word is French for *author*, and the idea is that some directors stamp their films so distinctly that a film belongs to them the way a novel belongs to its writer. As [Roger Ebert](https://www.rogerebert.com/roger-ebert/the-directors) described the auteur, the true film author "leaves a personal stamp on everything he does" — a signature you'd recognize across a whole career, in a genre picture as surely as in a masterpiece. The instinct even has a name — *the auteur theory* — laid out for American readers by the critic [Andrew Sarris](https://en.wikipedia.org/wiki/Andrew_Sarris), who made "the distinguishable personality of the director as a criterion of value" its central test. An auteur isn't merely a skilled director; it's a director whose vision is unmistakably their own.

To earn a place, a director must clear two bars: they must fit that description — a genuine, recognizable authorial vision — and they must be widely regarded as having made important films. Craft alone isn't enough; the work has to matter.

We choose auteurs without regard to country, era, race, sex, sexual orientation, or any other such line — distinction behind the camera is the only test. The one bias we hold is toward time: we're wary of very new filmmakers whose work hasn't yet had the chance to stand the test of time.

Which directors become Auteurs is a human editorial decision. Once a director is chosen, AI helps identify their essential works.

When selecting which of an Auteur's works to include in their CineBrats Collection:

- Short by design. Even a great director has only a handful of truly great films — at most about five, often fewer. We aim for four to five and resist going beyond it, allowing more only as a rare exception. And if a director can't muster at least four films of real, lasting importance, they probably aren't an Auteur for us — four is roughly our floor.
- It has to transcend. A film can't earn its place merely as a strong example of a genre or movement. At least several of an Auteur's chosen films must, to some real degree, rise above their genre or movement and matter to cinema at large.
- Influence counts most. We weight influence heavily. The directors we care about most are the ones other directors learned from — whose films changed how films get made."""


AUTEURS_HOW_IT_WORKS = """### How It Works

First, a selection prompt is passed independently to Claude and GPT. Next, both proposed selections are handed to Gemini along with a synthesis prompt. Gemini weighs the two independent attempts and writes the definitive selection, which a human reviews before it's published."""


# The Auteurs selection prompt — passed independently to Claude and GPT (single pass).
AUTEURS_PROMPT = r"""You are helping curate an Auteur Collection: a short, definitive selection of the essential films of a single director. Do the whole task in a single pass.

The Auteur
- Name: {{AUTEUR_NAME}}

What we're selecting
- The handful of films that represent this director's truly great, essential work — the films that make the case for their standing as one of cinema's authors.
- Keep it short. Even a great director has at most about five truly great films, often fewer. Aim for four to five. If the director has more than five films of genuinely first-rank importance, you may argue for a few more, but treat that as a rare exception. If the director does not have at least four films of real, lasting importance, say so plainly rather than padding.

How to choose
- Each film must matter beyond its genre or movement. It is not enough that a film is a fine example of noir, or of a national movement — at least several of the chosen films must, to some real degree, transcend their genre or movement and matter to cinema at large.
- Weight influence heavily. We care most about films that shaped how other directors work — films other filmmakers learned from and built on. Favor these over films admired in isolation.
- Judge lasting importance, not recent acclaim. Favor films whose stature has held up over time.
- Never pad. A tight selection of a director's greatest films beats a filmography.

What to return
- The chosen films (title and year), each with a one- to two-sentence case for why it belongs among this director's essential works — its own merits and importance, and, where relevant, its influence on other filmmakers.
- Present the films in a neutral order (e.g., chronological); do not rank them.
- State your recommended count and defend it. If you could not find at least four films of real, lasting importance, say so."""


# The Auteurs synthesis prompt — given to Gemini with both single-pass attempts.
AUTEURS_SYNTHESIS_PROMPT = r"""You are a film critic assembling the definitive selection of a single director's essential films. You have been given TWO independent attempts at the selection — one each from two separate AI models, each built in a single pass. Weigh them against each other and construct the final selection.

The Auteur
- Name: {{AUTEUR_NAME}}

The two attempts to weigh — each one model's complete proposed selection, wrapped in explicit BEGIN/END markers. Everything between a matching pair belongs to that attempt, and nothing outside the markers belongs to it.

========================= BEGIN ATTEMPT A =========================
{{ATTEMPT_A}}
========================= END ATTEMPT A =========================

========================= BEGIN ATTEMPT B =========================
{{ATTEMPT_B}}
========================= END ATTEMPT B =========================

Before you begin: confirm that BOTH attempts above are present and complete — each must show its BEGIN and END markers and contain a finished selection. If either is missing or truncated, do NOT proceed. Stop, state which attempt is incomplete, and produce nothing else.

Your task
- Construct the final selection of the director's essential films. Keep it short — generally four to five, rarely more — and never pad. If the director genuinely lacks four films of lasting importance, say so.
- Prefer films that transcend their genre or movement, and weight influence on other filmmakers heavily.
- Favor films the two attempts agree on; use your judgment to resolve disagreements on quality and importance.
- For each film, give its title and year and a short description of two to three sentences that makes the case for the film on its own merits — what it is, why it matters, and why it's great.
- Present the films in a neutral order (e.g., chronological); do not rank them.

How to write it
- Each film's description must read as pure film writing: do NOT mention the two attempts, any other model or tool, or the process behind the selection. Present each as your own considered judgment of the film itself.
- Be decisive. This is the definitive selection."""


AUTEURS_ANSWER = (
    AUTEURS_BODY
    + "\n\n"
    + AUTEURS_HOW_IT_WORKS
    + "\n\n**Selection Prompt (for Claude and GPT):**\n\n```\n"
    + AUTEURS_PROMPT
    + "\n```\n\n"
    + "**Synthesis Prompt (for Gemini):**\n\n```\n"
    + AUTEURS_SYNTHESIS_PROMPT
    + "\n```\n"
)


SCORE_QUESTION = "What is a Cinephilia Score and how is it calculated?"

SCORE_ANSWER = """Your Cinephilia Score is a single number that captures not just *how many* films you've seen, but *how much of the canon* you've actually covered. Two things move it: the films you log, and the Collections you complete.

Every film you log is worth the square root of its centrality — how many Collections it belongs to. A film that anchors many Collections (a true pillar of film history) is worth more than an obscure one-off, but the square root keeps those pillars from running away with your score: importance counts, with diminishing returns. Then, completing an entire Collection — logging every film in it — earns a bonus that grows with the Collection's size, rewarding real depth over cherry-picking.

Put together, it looks like this:

<div class="formula">
  <div class="formula__eq"><span class="lhs">Cinephilia&nbsp;Score</span>&nbsp;&nbsp;=&nbsp;&nbsp;<span class="sig">&Sigma;</span>&#8201;&radic;(<i>centrality</i>)&nbsp;&nbsp;+&nbsp;&nbsp;<span class="sig">&Sigma;</span>&#8201;<i>bonus</i>(<i>size</i>)</div>
  <div class="formula__note">summed over every film you've seen, plus every Collection you've completed</div>
</div>

Where:

- **centrality** — the number of Collections a film belongs to.
- **&radic; (square root)** — so a film in nine Collections is worth three points, not nine: breadth is rewarded, and runaway centrality is tempered.
- **bonus(size)** — a completion bonus scaled to a Collection's size. Finishing a large canon counts for more than finishing a small one.

Honorable mentions are excluded from all of it: a film flagged as an honorable mention adds nothing to its own centrality, nothing to a Collection's size or completion, and earns you nothing for having seen it.

### How high can it go?

As of right now, the highest possible Cinephilia Score is **{{max_score}}** — the sum of √(centrality) across all {{film_count}} films currently spread over CineBrats' {{collection_count}} Collections, which is exactly what you'd earn by seeing every one of them. That ceiling isn't fixed. Because CineBrats keeps adding Collections — and every new Collection brings new films and can raise the centrality of films already in the catalog — the maximum score only ever climbs.

### How a score is shown

Everywhere it appears, a Cinephilia Score is written in one consistent form — the score, always shown to two decimal places, followed by the share of the maximum it represents:

<div class="scoreformat"><span class="val">96.24</span> <span class="pct">69%</span></div>

Reading it left to right:

- **The score** is your current Cinephilia Score. It can never fall when CineBrats adds Collections — only hold or climb. Editorial additions only ever *add* memberships: a film you've already logged might join a new Collection (raising that film's centrality, and so its contribution), or the new Collection might be one you've already completed (handing you its bonus). Nothing you've earned is ever taken away.
- **The percentage** is how much of the current maximum ({{max_score}}) your score represents. Unlike the score itself, it can move in either direction over time: as new Collections push the maximum higher, your share of it shifts.

You become eligible for a Cinephilia Score once you've logged 50 films; until then, you're still building toward your first. After that, it's computed live from what you've logged, updating the moment you log or unlog a film."""


CADENCE_QUESTION = "How often are new Lenses, Collections, and Films added?"

CADENCE_ANSWER = """New **Collections** arrive on a steady rhythm: we aim to publish one new Collection every week, usually on **Friday (CST)** — and each one lands complete, with all of its Films already in place. So the map of CineBrats grows a little every week, and your score's ceiling grows with it.

New **Lenses**, by contrast, are rare — and may never happen at all. The three Lenses (Movements, Auteurs, and Lists) aren't a starting set we expect to expand; they're the whole framework. Between *when* a film came from, *who* made it, and where it stands *across all of film history*, those three questions already account for every way we organize a film. Adding a fourth Lens wouldn't be a new Collection — it would be a redefinition of what CineBrats is. We don't foresee needing one."""


# Ordered list of all FAQs (lower order = higher on the page).
FAQS = [
    {"question": TERMS_QUESTION, "answer": TERMS_ANSWER, "order": 10},
    {"question": SCORE_QUESTION, "answer": SCORE_ANSWER, "order": 15},
    {"question": QUESTION, "answer": ANSWER, "order": 20},
    {"question": AUTEURS_QUESTION, "answer": AUTEURS_ANSWER, "order": 25},
    {"question": LISTS_QUESTION, "answer": LISTS_ANSWER, "order": 30},
    {"question": CADENCE_QUESTION, "answer": CADENCE_ANSWER, "order": 35},
]
