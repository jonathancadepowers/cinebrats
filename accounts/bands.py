"""The resonance bands — one definition of what a rating MEANS.

A rating is a single 0–1 decimal, and two surfaces group films by it: the
profile's "All films watched" sections and ``/logger``'s edit-mode RATED
filter. They used to be able to disagree, which is the whole reason this
module exists — the band table lives here, and both read it.

**The bounds are EXACT two-decimal values and BOTH ARE INCLUSIVE.** That is
not a detail: ``UserFilm.rating`` is a ``DecimalField(decimal_places=2)``, so
0.74 is the largest value below 0.75 and the bands can tile the range without
sharing an edge. The table used to end its top band at a ``1.001`` sentinel,
which read correctly in Python and WRONGLY in SQL — Django quantizes a lookup
value to the field's ``decimal_places``, so ``rating__lt=1.001`` becomes
``rating < 1.00`` and silently dropped every perfect rating. With an inclusive
two-decimal pair the same two numbers are correct in both, so a band can be
filtered in the database without a second, divergent definition of itself.

The printed range reads high-number-first and shows the band's conceptual
quartile edges ("0.75 – 0.50"), which is what members have always seen; the
bounds beside it are how that quartile is actually cut, with the higher band
taking the shared edge.
"""

# (lo, hi, phrase, range label) — both bounds inclusive, high band first.
RATING_BANDS = [
    (0.75, 1.00, "Deep Resonance", "1.00 – 0.75"),
    (0.50, 0.74, "Strong Resonance", "0.75 – 0.50"),
    (0.25, 0.49, "Faint Resonance", "0.50 – 0.25"),
    (0.00, 0.24, "Little Resonance", "0.25 – 0.00"),
]


def band_index(rating):
    """Which band a rating falls in, or ``None`` for an unrated film.

    The single "which band is this film in" decision. Anything bucketing by
    resonance calls this rather than re-stating the comparison.
    """
    if rating is None:
        return None
    r = float(rating)
    for i, (lo, hi, _phrase, _rng) in enumerate(RATING_BANDS):
        if lo <= r <= hi:
            return i
    return None
