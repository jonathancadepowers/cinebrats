"""The small display filters in ``accounts.templatetags.cb_text``.

They are presentation only — none of them touches a stored value — but they
are applied in enough places that a change to one of them moves type on half
the site, so they get spelled out here.
"""

from decimal import Decimal

from django.template import Context, Template

from accounts.templatetags.cb_text import commas, last_names, points_or_zero


def _render(source, **ctx):
    return Template("{% load cb_text %}" + source).render(Context(ctx))


class TestCommas:
    """Every number shown in the UI carries thousands separators, the same
    rule ``scoring.fmt_points`` already holds points to."""

    def test_it_groups_thousands(self):
        assert commas(1014) == "1,014"
        assert commas(1234567) == "1,234,567"

    def test_a_number_that_needs_no_separator_is_unchanged(self):
        assert commas(0) == "0"
        assert commas(999) == "999"

    def test_it_reads_a_number_that_arrived_as_a_string(self):
        """Counts reach a template as strings often enough — from a JSON
        payload, or a value already run through another filter."""
        assert commas("1477") == "1,477"

    def test_anything_that_is_not_a_whole_number_is_handed_back_untouched(self):
        """Including a decimal string: points have their own formatter and
        must not be rounded off by passing through this one."""
        assert commas(None) is None
        assert commas("") == ""
        assert commas("Mulholland Drive") == "Mulholland Drive"
        assert commas("140.31") == "140.31"

    def test_a_decimal_is_a_number(self):
        assert commas(Decimal("2500")) == "2,500"

    def test_it_works_as_a_template_filter(self):
        assert _render("{{ n|commas }}", n=1014) == "1,014"


class TestPointsOrZero:
    def test_a_non_canon_films_zero_reads_as_a_bare_nought(self):
        """ "+0.00 Points" on a film that was never going to score reads as a
        rounding artifact; the site-wide two-decimal rule holds everywhere
        else."""
        assert points_or_zero("0.00") == "0"

    def test_every_other_figure_keeps_its_two_decimals(self):
        assert points_or_zero("1.00") == "1.00"
        assert points_or_zero("140.31") == "140.31"


class TestLastNames:
    def test_each_credit_is_cut_to_its_last_word(self):
        assert last_names("Alfred Hitchcock, Ethan Coen") == "Hitchcock, Coen"

    def test_a_one_word_name_survives(self):
        assert last_names("Hitchcock") == "Hitchcock"

    def test_an_empty_credit_is_handed_back(self):
        assert last_names("") == ""
        assert last_names(None) is None
