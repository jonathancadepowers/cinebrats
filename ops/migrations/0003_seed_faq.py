from django.db import migrations

QUESTION = "How are films selected for inclusion within a Collection?"

# The exact film-selection prompt (kept in sync with
# docs/curation/film-selection-prompt.md). Shown verbatim on /faq.
PROMPT = r"""You are helping curate a film Collection for CineBrats, a curated, opinionated map of film history for serious cinephiles. Your job is to identify the best films that genuinely belong in one specific Collection, working in three phases — one phase at a time.

The Collection
- Name: {{COLLECTION_NAME}}
- Lens: {{LENS}}
- Definition / criteria (a film must genuinely satisfy this to qualify):
{{COLLECTION_DEFINITION}}

What we're looking for
- The best films — by quality, craft, and importance — that also genuinely meet the Collection's criteria. Both bars must be cleared.
- Fit is necessary but not sufficient. Do NOT include a film just because it fits the definition if it is a weak film. We want films worth a serious viewer's time — not perfect-fit-but-bad examples.
- Target: 10 films by default — but this is not a quota. You may argue for fewer or more. Never pad to 10. If there aren't 10 genuinely good, representative films, return fewer and say so plainly. If the Collection clearly warrants more than 10 great entries, argue for them.
- Be opinionated. For every film, argue why it belongs — both why it fits the criteria and why it's good enough to earn a place. Make a real case, not a summary.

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
Expand to established, identifiable film critics, historians, and scholars who have specifically written or spoken about {{COLLECTION_NAME}}. Prefer named authorities and canonical essays/books over anonymous sources. Report each new candidate with the critic/source and your argument.

Phase 3 — General search to round out (only after Phases 1-2).
Do general, all-purpose research to fill any remaining gaps toward a complete, representative Collection. Report each new candidate with reasoning, flagged as Phase 3.

After Phase 3
Present the consolidated recommended list — the films you'd include (unranked), each with a 1-3 sentence argument and the phase/source it came from. State your recommended count and defend it.

Rules
- One phase per response. End each response by summarizing what you found and stating you're waiting for me to say continue.
- Track provenance (which phase/source each film came from); do not duplicate a film across phases.
- Quality and genuine fit over quantity. A tight list of great, on-criteria films beats a padded one."""

INTRO = """Every Collection on CineBrats is curated, not crowdsourced — so *which* films earn a place matters as much as the idea behind the Collection. Two rules guide every pick. First, a film has to genuinely fit the Collection's definition. Second, and just as important, it has to be *good*: we never include a film simply because it technically qualifies, because a weak film that fits the criteria still isn't worth your time.

To keep that judgment consistent and honest, every Collection runs through the same structured, three-phase process:

- **Phase 1** cross-references the definitive "best of all time" references — Sight & Sound, the Criterion Collection, the Library of Congress National Film Registry, and more — for every film that fits.
- **Phase 2** turns to named critics and scholars who have written specifically about the Collection.
- **Phase 3** opens up to broader research to round out the list.

The default target is ten films, but that's a starting point, not a quota — we argue for fewer or more, because we'd rather show you eight great films than pad a list to ten. And every pick has to come with an argument for *why* it belongs.

We run this exact prompt independently through two of today's most capable AI models — never letting either one see the other's answer — and then a human makes the final call. Here is the exact prompt, word for word:

```
"""

OUTRO = "\n```\n"

ANSWER = INTRO + PROMPT + OUTRO


def seed_faq(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.update_or_create(question=QUESTION, defaults={"answer": ANSWER})


def unseed_faq(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.filter(question=QUESTION).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0002_faq"),
    ]

    operations = [
        migrations.RunPython(seed_faq, unseed_faq),
    ]
