"""The film modal's description is editor/AI-authored and may contain HTML
(e.g. a `<a href>` link inside a justification), so it must be rendered as HTML,
not shown as literal text. Regression guard for the two in-sync modal copies:
both must assign the description via `innerHTML`, never `textContent`.
"""

from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_MODAL_COPIES = (
    _ROOT / "templates" / "partials" / "_film_modal_js.html",
    _ROOT / "templates" / "discover.html",
)


@pytest.mark.parametrize("path", _MODAL_COPIES, ids=lambda p: p.name)
def test_modal_renders_description_as_html(path):
    src = path.read_text()
    # renders the description as HTML (links inside justifications must work)
    assert "el.just.innerHTML = d.desc" in src, (
        f"{path.name} must render desc via innerHTML"
    )
    # and never regresses to textContent (which shows raw HTML as literal text)
    assert "el.just.textContent = d.desc" not in src, (
        f"{path.name} uses textContent for desc — HTML would show as literal text"
    )
