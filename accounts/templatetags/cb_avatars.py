from django import template
from django.utils.safestring import mark_safe

from accounts.avatars import inner, offset

register = template.Library()


@register.simple_tag
def avatar_svg(slug, css_class="avatar__icon"):
    """Render a CineBrats avatar as an inline SVG in the house monoline style.
    The wrapper matches the original top-bar ghost so any avatar inherits size,
    stroke, and ``currentColor`` from CSS. A per-icon centering nudge keeps every
    glyph visually centered in the viewBox."""
    body = inner(slug)
    dx, dy = offset(slug)
    if dx or dy:
        body = f'<g transform="translate({dx} {dy})">{body}</g>'
    return mark_safe(
        f'<svg class="{css_class}" viewBox="0 0 24 24" fill="none" '
        f'stroke="currentColor" stroke-width="1.7" stroke-linecap="round" '
        f'stroke-linejoin="round" aria-hidden="true">{body}</svg>'
    )
