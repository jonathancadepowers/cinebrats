import markdown as _markdown
from django import template
from django.utils.safestring import mark_safe

register = template.Library()


@register.filter(name="markdown")
def markdown(value):
    """Render trusted, editor-authored Markdown to safe HTML.

    Authors are trusted (staff, via admin/seed) — not the public — so rendering
    the HTML is acceptable. `fenced_code` supports ``` blocks (e.g. the film-
    selection prompt on /faq).
    """
    html = _markdown.markdown(value or "", extensions=["fenced_code", "sane_lists"])
    return mark_safe(html)
