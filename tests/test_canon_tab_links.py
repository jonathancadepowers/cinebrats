"""The Canon tab's collection names are links, and must LOOK like links.

The underline was declared from the start and never painted: the button clips
its overflow (for the ellipsis) to a box one line tall, and the rule sits just
below that box. Padding under the text is what lets it show.
"""

import re
from pathlib import Path

_TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "home_page.html"


def _rule():
    css = _TEMPLATE.read_text(encoding="utf-8")
    m = re.search(r"\.crow td\.crow__name \.crow__link\{([^}]*)\}", css)
    assert m, "the collection-name link rule is missing"
    return m.group(1)


def test_the_name_is_underlined_at_rest():
    assert "text-decoration:underline" in _rule()


def test_the_underline_has_room_to_be_painted():
    """A clipped box needs padding at least as deep as the underline's offset
    plus its thickness, or the line lands outside it."""
    rule = _rule()
    assert "overflow:hidden" in rule
    offset = int(re.search(r"text-underline-offset:(\d+)px", rule).group(1))
    thick = int(re.search(r"text-decoration-thickness:(\d+)px", rule).group(1))
    pad = int(re.search(r"padding-bottom:(\d+)px", rule).group(1))
    # ~2px of the line box already sits under the baseline at this size.
    assert pad + 2 >= offset + thick


def test_the_row_is_no_taller_for_it():
    rule = _rule()
    pad = re.search(r"padding-bottom:(\d+)px", rule).group(1)
    assert f"margin-bottom:-{pad}px" in rule
