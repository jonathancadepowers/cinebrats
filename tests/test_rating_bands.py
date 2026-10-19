"""The resonance bands — the one definition of what a rating means.

Two surfaces group a member's films by these bands: the profile's "All films
watched" sections (in Python) and /logger's edit-mode RATED filter (in SQL).
They can only both be right because they read the same pair of bounds, so
what is pinned here is the shape of that pair, not either surface's use of it.
"""

from decimal import Decimal

import pytest

from accounts.bands import RATING_BANDS, band_index


class TestTheBandsCoverTheScale:
    def test_they_tile_0_to_1_with_no_gap_and_no_overlap(self):
        """Every two-decimal rating lands in exactly one band. A gap would
        hide films from every filter at once; an overlap would double-count
        them and make the band totals disagree with the log."""
        hits = [
            sum(1 for lo, hi, _p, _r in RATING_BANDS if lo <= n / 100 <= hi)
            for n in range(101)
        ]

        assert hits == [1] * 101

    def test_no_bound_is_finer_than_the_rating_field_itself(self):
        """``UserFilm.rating`` is a ``DecimalField(decimal_places=2)``, and
        Django quantizes a lookup value to that — a bound with a third
        decimal (the 1.001 sentinel this table used to carry) reads one way
        in Python and another in SQL."""
        for lo, hi, phrase, _rng in RATING_BANDS:
            for bound in (lo, hi):
                assert Decimal(str(bound)) == Decimal(str(bound)).quantize(
                    Decimal("0.01")
                ), phrase

    def test_the_bands_run_high_to_low(self):
        assert [b[0] for b in RATING_BANDS] == sorted(
            (b[0] for b in RATING_BANDS), reverse=True
        )


class TestBandIndex:
    @pytest.mark.parametrize(
        ("rating", "expected"),
        [
            ("1.00", 0),
            ("0.75", 0),
            ("0.74", 1),
            ("0.50", 1),
            ("0.25", 2),
            ("0.24", 3),
            ("0.00", 3),
        ],
    )
    def test_an_edge_rating_lands_in_the_higher_band(self, rating, expected):
        """The printed ranges share their edges ("1.00 – 0.75" over
        "0.75 – 0.50"); the higher band takes the shared value."""
        assert band_index(Decimal(rating)) == expected

    def test_an_unrated_film_is_in_no_band(self):
        """Not a resonance level — no verdict yet. Both surfaces give it its
        own group rather than guessing one."""
        assert band_index(None) is None
