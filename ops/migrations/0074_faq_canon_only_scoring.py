"""Rewrite the Cinephilia Score explainer for canon-only scoring.

Points now come only from a film's Collection memberships (``base_z = 0``), and
Auteur membership carries its own weight, so the Guide's "every film earns a
small base amount" wording and its worked examples were both wrong.
"""

from django.db import migrations

_MATCH = "Cinephilia Score and how is it calculated"

ANSWER = """Your Cinephilia Score estimates how much of film history's canon you've seen — and it's built to reward *importance*, not just *volume*. Two things move it: the films you log and the Collections you complete.

### Points come from the canon

A film earns you points *because it belongs to Collections*. That's the whole idea. Log a film that sits in no Collection — a comfort watch, a comedy special, something nobody would call essential — and it's worth exactly **0.00**. It still shows up in your Activity and your film log; it just doesn't move your score.

Inside the canon, a film earns more the more often it shows up in the parts of the catalog that signal importance: a little for each **Auteur** Collection it belongs to, a bit more for each **Movement**, and more still for each **List** it lands on. If a film sits on our one definitive “spine” list ([[coll:the-greatest-films-of-all-time]]), it gets an extra premium on top.

Here’s the formula we use to determine how many points any given film is worth:

<div class="formula">
  <div class="formula__eq"><span class="lhs">film&nbsp;value</span>&nbsp;=&nbsp;<i>auteur</i>&#8201;&middot;&#8201;&radic;(<i>auteurs</i>)&nbsp;+&nbsp;<i>movement</i>&#8201;&middot;&#8201;&radic;(<i>movements</i>)&nbsp;+&nbsp;<i>list</i>&#8201;&middot;&#8201;&radic;(<i>lists</i>)&nbsp;+&nbsp;<i>spine&nbsp;premium</i></div>
  <div class="formula__note">summed over every film you've seen</div>
</div>

To note:

- **Auteur membership counts, but counts least.** An important director making a film doesn't automatically make the film itself important — so a film carried only by its director's name earns the smallest amount we award.
- **Appearing on more Lists helps a film’s score, but with diminishing returns.** A film on four Lists is worth more than one on a single List, but not four times as much.

### Finishing counts

You're rewarded for **completing** a Collection. Bigger Collections are worth more to finish, and more prestigious ones count for more.

<div class="formula">
  <div class="formula__eq"><span class="lhs">completion&nbsp;bonus</span>&nbsp;=&nbsp;<i>weight</i>&#8201;&middot;&#8201;&radic;(<i>Collection&nbsp;size</i>)</div>
  <div class="formula__note">for each Collection you've fully completed — weight rises Auteur &rarr; Movement &rarr; List &rarr; spine</div>
</div>

### Worked examples

Here's how a few real films in the catalog actually score, at the current point weights:

- **Chinatown (1974)** is in the *New Hollywood Movement* Collection, on the *Greatest 250 Films of All Time* spine List, and in the *Roman Polanski* Auteur Collection. It collects all three memberships plus the spine premium, for a total of **{{ex_movement_spine}}** points.

- **Shoah (1985)** sits on two lists — the spine *and* *Greatest Documentaries*. The two memberships don't simply add up; the square root tempers them, so it lands at **{{ex_two_lists_spine}}** points.

- **Snowpiercer (2013)** appears only in the *Bong Joon-ho* Auteur Collection. That's the smallest membership we award, so it's worth **{{ex_ordinary}}** points.

- **Paddington 2 (2017)** is in no Collection at all. Log it and you'll have logged it — but it adds **0.00** to your score.

### How high can it go?

Right now, the highest possible Cinephilia Score is **{{max_score}}** — every film's value across all {{film_count}} films currently spread over CineBrats' {{collection_count}} Collections, plus every completion bonus, which is exactly what you'd earn by seeing all of them. That ceiling isn't fixed. Because CineBrats keeps adding Collections — and every new Collection brings new films and can raise the value of films already in the catalog — the maximum only ever climbs.

### How a score is shown

Everywhere it appears, a Cinephilia Score is written in one consistent form:

<div class="scoredemo"><span class="scoreband"><span class="val">58.40</span><span class="pct">12%</span></span></div>

Reading it left to right:

- **The score** is your current Cinephilia Score. It can never fall when CineBrats adds Collections — only hold or climb. Editorial additions *add* memberships: a film you've already logged might join a new Collection (raising its value), or the new Collection might be one you've already completed (handing you its bonus).
- **The percentage** is how much of the current maximum your score represents. Unlike the score itself, it can move in either direction over time: as new Collections push the maximum higher, your share of it shifts."""


def forwards(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.filter(question__icontains=_MATCH).update(answer=ANSWER)


class Migration(migrations.Migration):
    dependencies = [("ops", "0073_faq_new_features")]

    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
