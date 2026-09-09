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


# [[coll:<slug>]] — an editorial reference to another Collection. Rendered as a
# link that shows that collection's CURRENT name, so renaming the collection
# updates every description that references it (the slug is stable; the name is
# resolved live). Apply BEFORE `markdown` (the resulting <a> passes through).
_COLL_TOKEN = re.compile(r"\[\[coll:([a-z0-9][a-z0-9-]*)\]\]")


@register.filter(name="coll_links")
def coll_links(value):
    """Expand [[coll:<slug>]] tokens to live-named links into that collection's
    drill-in on the public canon. An unknown slug falls back to its de-slugged
    words (no link) rather than a raw token.

    There is no standalone /c/<slug>/ page to link to anymore, so the link
    always points at the PUBLIC canon's drill-in (/canon/#/c/<slug>) — a fixed,
    always-valid address regardless of which surface (member or public) the
    description is being rendered on."""
    from django.utils.html import escape

    value = value or ""
    slugs = set(_COLL_TOKEN.findall(value))
    if not slugs:
        return value
    from catalog.models import Collection

    names = dict(Collection.objects.filter(slug__in=slugs).values_list("slug", "name"))

    def repl(m):
        slug = m.group(1)
        name = names.get(slug)
        if not name:
            return escape(slug.replace("-", " ").title())
        return f'<a href="/canon/#/c/{slug}">{escape(name)}</a>'

    return _COLL_TOKEN.sub(repl, value)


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
