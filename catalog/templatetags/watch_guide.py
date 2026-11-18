"""Template filters for a Watch Guide's written points.

A point's text may mark a name or term for looking up by wrapping it in double
square brackets — ``[[Giuseppe Garibaldi]]`` — which the model does as it
writes (see ``ai.watch_guide``) and an editor can do by hand. ``wiki_links``
turns each into a link to a Wikipedia search for it; ``wiki_plain`` drops the
brackets and keeps the words.

The stored text stays plain. Everything here is escaped piece by piece, so
nothing in a guide — written by a model or pasted by an editor — reaches the
page as markup.
"""

import re
from urllib.parse import quote_plus

from django import template
from django.utils.html import conditional_escape, format_html, format_html_join

register = template.Library()

# A marked term: no brackets inside, and short — a name, not a sentence.
TERM = re.compile(r"\[\[([^\[\]]{1,120})\]\]")
_STRAY = re.compile(r"\[\[|\]\]")

# Special:Search goes straight to the article when one has exactly this title,
# and to the search results when none does — so a slightly-off name still lands
# somewhere useful, where a direct article link would be a dead page.
WIKIPEDIA_SEARCH = "https://en.wikipedia.org/wiki/Special:Search?search="


def wikipedia_url(term):
    return WIKIPEDIA_SEARCH + quote_plus(" ".join(term.split()))


def _plain(text):
    """A stretch of text between marked terms: any half-open bracket pair the
    writer left behind is dropped rather than shown."""
    return _STRAY.sub("", text)


@register.filter
def wiki_links(value):
    """``value`` as safe HTML, with each ``[[term]]`` a link to a Wikipedia
    search for it (opening in a new tab) and everything else escaped."""
    text = str(value or "")
    parts, pos = [], 0
    for match in TERM.finditer(text):
        parts.append(conditional_escape(_plain(text[pos : match.start()])))
        term = " ".join(match.group(1).split())
        if term:
            parts.append(
                format_html(
                    '<a class="wgwiki" href="{}" target="_blank" rel="noopener">{}</a>',
                    wikipedia_url(term),
                    term,
                )
            )
        pos = match.end()
    parts.append(conditional_escape(_plain(text[pos:])))
    return format_html_join("", "{}", ((part,) for part in parts))


@register.filter
def wiki_plain(value):
    """``value`` with the brackets gone and the words kept — for a line that is
    not allowed links (a point's bold claim)."""
    return _plain(TERM.sub(lambda m: m.group(1), str(value or "")))
