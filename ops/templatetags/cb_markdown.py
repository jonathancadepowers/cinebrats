import re

import markdown as _markdown
from django import template
from django.utils.safestring import mark_safe

register = template.Library()

# add target/rel to any external (http/https) <a> that doesn't already have a target
_EXT_LINK = re.compile(r'<a\b([^>]*\bhref="https?://[^"]*"[^>]*)>', re.I)


def _render(value):
    return _markdown.markdown(value or "", extensions=["fenced_code", "sane_lists"])


def _open_external_in_new_tab(html):
    def repl(m):
        attrs = m.group(1)
        if "target=" in attrs.lower():
            return m.group(0)
        return f'<a {attrs.strip()} target="_blank" rel="noopener">'

    return _EXT_LINK.sub(repl, html)


@register.filter(name="markdown")
def markdown(value):
    """Render trusted, editor-authored Markdown to safe HTML.

    Authors are trusted (staff, via admin/seed) — not the public — so rendering
    the HTML is acceptable. `fenced_code` supports ``` blocks (e.g. the film-
    selection prompt on /faq).
    """
    return mark_safe(_render(value))


@register.filter(name="markdown_extlinks")
def markdown_extlinks(value):
    """Same as ``markdown`` but every external (http/https) link opens in a new
    tab (``target="_blank" rel="noopener"``). Used on /guide."""
    return mark_safe(_open_external_in_new_tab(_render(value)))
