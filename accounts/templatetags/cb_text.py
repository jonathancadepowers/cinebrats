from django import template

register = template.Library()


@register.filter
def points_or_zero(value):
    """The Activity feed's "+N Points" reads oddly as "+0.00" for a non-canon
    film — show a bare "0" there. Everywhere else on the site still goes
    through ``fmt_points`` untouched (its 2-decimal format is the site-wide
    rule); this only swaps the exact-zero string for this one display."""
    return "0" if value == "0.00" else value


@register.filter
def last_names(value):
    """Each comma-separated name reduced to its last word — "Alfred Hitchcock,
    Ethan Coen" -> "Hitchcock, Coen". Used where a full director credit is too
    wide for the space (the Recently Watched cards)."""
    if not value:
        return value
    names = [n.strip() for n in value.split(",") if n.strip()]
    return ", ".join(n.split()[-1] if n.split() else n for n in names)


@register.filter
def commas(value):
    """A whole number with thousands separators — "1477" -> "1,477". The site
    already requires this of every points figure (``scoring.fmt_points``); this
    is the same rule for plain counts. Anything that isn't a number is handed
    back untouched."""
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return value
