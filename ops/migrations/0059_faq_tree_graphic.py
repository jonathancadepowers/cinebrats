import re

from django.db import migrations

# Replace the ASCII-art landscape diagram with a stylized HTML/CSS tree (styled
# by .cbtree rules in templates/faq.html). Kept on a single line so Python-
# Markdown treats it as one raw HTML block and passes it through untouched.
TREE = (
    '<div class="cbtree"><div class="cbtree__root">CineBrats</div><ul>'
    '<li class="cbt-lens cbt-lens--mov"><span class="cbt-name">Movements</span> <span class="cbt-q">— when &amp; where?</span><ul>'
    '<li class="cbt-coll">French New Wave<ul>'
    '<li class="cbt-film">Breathless <span class="cbt-yr">1960</span> <span class="cbt-mk">★</span></li>'
    '<li class="cbt-film">Cléo from 5 to 7 <span class="cbt-yr">1962</span> <span class="cbt-mk">◆</span></li>'
    '<li class="cbt-film">The 400 Blows <span class="cbt-yr">1959</span></li></ul></li>'
    '<li class="cbt-coll">Mumblecore<ul>'
    '<li class="cbt-film">Funny Ha Ha <span class="cbt-yr">2003</span></li>'
    '<li class="cbt-film">Tiny Furniture <span class="cbt-yr">2010</span></li></ul></li>'
    '<li class="cbt-coll">Elevated Horror<ul>'
    '<li class="cbt-film">Get Out <span class="cbt-yr">2017</span></li>'
    '<li class="cbt-film">Hereditary <span class="cbt-yr">2018</span></li></ul></li></ul></li>'
    '<li class="cbt-lens cbt-lens--aut"><span class="cbt-name">Auteurs</span> <span class="cbt-q">— who made it?</span><ul>'
    '<li class="cbt-coll">Agnès Varda<ul>'
    '<li class="cbt-film">Cléo from 5 to 7 <span class="cbt-yr">1962</span> <span class="cbt-mk">◆</span></li>'
    '<li class="cbt-film">Vagabond <span class="cbt-yr">1985</span></li></ul></li>'
    '<li class="cbt-coll">Akira Kurosawa<ul>'
    '<li class="cbt-film">Seven Samurai <span class="cbt-yr">1954</span></li>'
    '<li class="cbt-film">Rashomon <span class="cbt-yr">1950</span></li></ul></li></ul></li>'
    '<li class="cbt-lens cbt-lens--lst"><span class="cbt-name">Lists</span> <span class="cbt-q">— among the greatest?</span><ul>'
    '<li class="cbt-coll">The Greatest Films of All Time <span class="cbt-spine">· the spine</span><ul>'
    '<li class="cbt-film">Breathless <span class="cbt-yr">1960</span> <span class="cbt-mk">★</span></li>'
    '<li class="cbt-film">Tokyo Story <span class="cbt-yr">1953</span></li>'
    '<li class="cbt-film">Vertigo <span class="cbt-yr">1958</span></li></ul></li>'
    '<li class="cbt-coll">The Greatest Documentaries<ul>'
    '<li class="cbt-film">Shoah <span class="cbt-yr">1985</span></li>'
    '<li class="cbt-film">Sans Soleil <span class="cbt-yr">1983</span></li></ul></li></ul></li></ul></div>'
)

FENCE = re.compile(r"```\nCineBrats.*?```", re.S)


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for f in Faq.objects.all():
        if "```\nCineBrats" in f.answer:
            f.answer = FENCE.sub(lambda m: TREE, f.answer)
            f.save(update_fields=["answer"])


def backward(apps, schema_editor):
    # One-way: the ASCII block is not restored.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("ops", "0058_faq_collapse_construction"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
