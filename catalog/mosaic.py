"""Deterministic generator for a Collection's abstract color-grid mosaic icon.

Seeded by the Collection slug, so a given slug always yields the same art. Art
is generated ONCE, at Collection creation (see ``Collection.save``), and stored
on the row (``icon_svg``) — this module is only invoked to mint art for a
brand-new collection, never on read.

Style: a 5x5 grid of colored cells on a cream mat, in the spirit of the plates
in Emily Vanderpoel's "Color Problems" — purely decorative, no representational
meaning.
"""
import zlib
from random import Random

# Vanderpoel-ish palette: mustards, ochres, brick, blues, greens, brown, pink,
# black. Cream is reserved for the mat + grid gaps, never a cell.
PALETTE = [
    "#d9a12e", "#e8c84a", "#c9772b", "#b5372b", "#2f3f7a", "#4f6f9c",
    "#9db8d6", "#3f8f6b", "#7d7a3a", "#6b4423", "#d98f97", "#1c1a17",
]
CREAM = "#efe6c8"
N = 5                        # grid is N x N
MARGIN = 1.4                 # cream mat around the grid (24-unit viewBox)
STEP = (24.0 - 2 * MARGIN) / N
GAP = 0.55                   # cream gap between cells


def _build_grid(slug):
    rng = Random(zlib.crc32(slug.encode()) & 0xFFFFFFFF)
    base = rng.choice(PALETTE)
    grid = [[base] * N for _ in range(N)]
    # Stamp several rectangular blocks — bands, nested squares and L-shapes
    # emerge from the overlaps (the structured, non-noisy look of the plates).
    for _ in range(rng.randint(5, 7)):
        w = rng.randint(1, N - 1)
        h = rng.randint(1, N - 1)
        x = rng.randint(0, N - w)
        y = rng.randint(0, N - h)
        col = rng.choice(PALETTE)
        for i in range(y, y + h):
            for j in range(x, x + w):
                grid[i][j] = col
    # Guarantee at least 4 distinct colors for liveliness.
    while len({c for row in grid for c in row}) < 4:
        i, j = rng.randrange(N), rng.randrange(N)
        grid[i][j] = rng.choice(PALETTE)
    return grid


def _svg(grid):
    """A complete, standalone SVG document (portable — saveable as an .svg)."""
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        'width="24" height="24">',
        f'<rect x="0" y="0" width="24" height="24" rx="2.2" fill="{CREAM}"/>',
    ]
    for i in range(N):
        for j in range(N):
            x = MARGIN + j * STEP + GAP / 2
            y = MARGIN + i * STEP + GAP / 2
            s = STEP - GAP
            parts.append(
                f'<rect x="{x:.2f}" y="{y:.2f}" width="{s:.2f}" height="{s:.2f}" '
                f'fill="{grid[i][j]}"/>'
            )
    parts.append("</svg>")
    return "".join(parts)


def generate(slug):
    """Return the standalone ``icon_svg`` mosaic for a collection slug."""
    return _svg(_build_grid(slug))
