"""The wizard's "Skip this step" control.

The bug this exists for: Skip is absolutely positioned ON TOP of the Continue
button, which spans the whole action bar. Disabling Skip with
``pointer-events:none`` therefore did not stop the click — it passed THROUGH to
Continue underneath, so pressing "Skip this step" on a finished step advanced the
wizard anyway, looking exactly as though Skip were still live.

A disabled ``<button>`` already swallows the hit without firing anything, so the
fix is to let it do that and never set pointer-events:none on it. That can't be
asserted through the test client (nothing here hit-tests), so these pin the two
things that made the bug possible.
"""

import re
from pathlib import Path

import pytest

_TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "onboarding.html"


@pytest.fixture(scope="module")
def css():
    return _TEMPLATE.read_text(encoding="utf-8")


def _rule(css_text, selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css_text)
    assert m, f"no rule found for {selector}"
    return m.group(1)


def test_a_disabled_skip_does_not_use_pointer_events_none(css):
    """It would pass the click through to the Continue button beneath it."""
    body = _rule(css, ".ob-skip:disabled")
    assert "pointer-events" not in body
    assert "color:" in body  # it must still read as unavailable


def test_the_has_variant_does_not_either(css):
    """The progressive-enhancement rule covers the same state, so it carries the
    same hazard."""
    body = _rule(
        css, ".ob-fit .ob-actions:has(.ob-btn--primary:not(:disabled)) .ob-skip"
    )
    assert "pointer-events" not in body


def test_the_disabled_rule_stands_alone(css):
    """:has() is not universally supported, and a selector LIST containing an
    unsupported selector is dropped whole — which would take the :disabled rule
    with it if they shared one."""
    assert re.search(r"\n\s*\.ob-skip:disabled\s*\{", css), "must be its own rule"


def test_skip_is_still_a_button_so_disabled_actually_blocks(css):
    """The guard relies on the element being a form control: `disabled` is inert
    on a link or a span."""
    markup = (_TEMPLATE.parent / "partials" / "_onboarding_wizard.html").read_text(
        encoding="utf-8"
    )
    for m in re.finditer(r"<(\w+)[^>]*data-ob-skip=", markup):
        assert m.group(1) == "button", "Skip must be a <button> for disabled to bite"


def test_the_click_guard_reads_the_step_state_at_click_time(css):
    """Belt and braces for a re-rendered bar: a delegated capture listener, not
    only a per-button one bound at boot."""
    assert "THE authoritative guard" in css
    assert "addEventListener('click'" in css


def test_the_letter_is_signed_with_the_founders_live_profile(css):
    """The signature linked a username that no longer exists, so the first
    link a visitor could follow from the front page was dead. The address
    printed and the address linked must also be the same one."""
    m = re.search(
        r'obd-letter__signrole"><a href="https://([^"]+?)/?"[^>]*>([^<]+)</a>', css
    )
    assert m, "the letter's signature link is missing"
    assert m.group(1) == m.group(2) == "cinebrats.com/jonathanpowers"
