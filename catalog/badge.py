"""Generator for a Collection's shareable "expert" badge.

A member earns a badge by completing a Collection (seeing every film in it). The
badge is a complete, standalone SVG built to be downloaded or posted to social
media, in the spirit of a Swiss/Blue-Note album plate: a flat colour field, a
rule-and-label masthead, the collection name set large, and the tracklist — here
the films — set small at the foot.

Storage + freshness
-------------------
The art is stored on the row (``Collection.badge_svg``) so an editor can hand-tune
it in /admin. Because the badge PRINTS THE FILM LIST, it has to be (re)minted
whenever membership changes — a fresh collection is created before its films are
attached, so a mint at ``Collection.save`` time alone would render an empty list.
``mint(collection)`` is the single entry point, and it is called from:

* ``Collection.save``  — so a brand-new collection always has art;
* ``scoring.mutations.add_membership`` / ``remove_membership`` — the single
  editorial write path for memberships, which covers the AI build pipeline,
  campaign enactment and admin edits alike;
* the ``mint_badges`` management command — backfill / force a re-mint.

Colour is picked deterministically from the slug, so a given collection always
gets the same plate.
"""

import re
import zlib
from html import escape  # escapes & < > " ' — safe for SVG text and attributes
from random import Random

# Eight plates, every one printed in the same rich black. The inks used to be a
# deeper shade of each field, which read as faded on the darker stocks — one true
# black keeps the type solid on all eight.
PLATE_INK = "#0b0b0a"
PALETTE = [
    {"bg": "#d9a520", "ink": PLATE_INK},  # mustard
    {"bg": "#8c2b16", "ink": PLATE_INK},  # brick
    {"bg": "#4c6577", "ink": PLATE_INK},  # slate blue
    {"bg": "#cbcbc9", "ink": PLATE_INK},  # newsprint grey
    {"bg": "#de3226", "ink": PLATE_INK},  # red
    {"bg": "#23543f", "ink": PLATE_INK},  # green
    {"bg": "#dd8c22", "ink": PLATE_INK},  # orange
    {"bg": "#6d5c2c", "ink": PLATE_INK},  # olive
]

# The master/summary badge gets its own stock — charcoal with cream ink — so it
# reads as the summary of the set rather than as one more collection plate. Each
# Lens gets a muted tint that stays legible on the dark field.
MASTER_PLATE = {"bg": "#1c1a17", "ink": "#e7e2d6"}
# The site accent, for the "BRATS" half of the wordmark.
BRAND_ACCENT = "#c8705e"
MASTER_LENS_INK = {
    "movements": "#c8705e",
    "auteurs": "#8296b8",
    "lists": "#6fa88d",
}

W, H = 620, 880  # portrait plate
PAD = 52
AVAIL = W - 2 * PAD  # printable width inside the margins
MAX_FILMS = 25  # films printed before the "and N more" line
BODY_LINE_H = 21  # baseline step of a body line, matched in _plate
LENS_WORD = {"movements": "MOVEMENT", "auteurs": "AUTEUR", "lists": "LIST"}

# Rough advance width per character, as a fraction of font-size, for Helvetica
# caps. Used to fit type to the plate without a font-metrics library.
EM_BOLD = 0.70
EM_REG = 0.60

# The member's name is per-VIEWER, not per-collection, so the stored art keeps a
# placeholder that ``render`` swaps for whoever is looking at it.
MEMBER_PLACEHOLDER = "{MEMBER}"
# Likewise the member's own profile URL — the badge is a share artefact, so it
# points back at whoever is holding it.
PROFILE_PLACEHOLDER = "{PROFILE}"


def palette_for(slug):
    """The plate a collection gets — deterministic, so it never changes."""
    rng = Random(zlib.crc32((slug or "collection").encode()) & 0xFFFFFFFF)
    return rng.choice(PALETTE)


def _wrap(text, per_line, max_lines=None):
    """Greedy word wrap tuned to the plate's type sizes (no font measuring)."""
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if len(trial) > per_line and cur:
            lines.append(cur)
            cur = w
        else:
            cur = trial
    if cur:
        lines.append(cur)
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
    return lines


def _flow(items, per_line, sep_fill=None):
    """Wrap a slash-separated run of COLOURED items into lines.

    ``items`` is ``[(text, fill, bold), …]``. Wrapping happens at WORD level, not
    item level, so the run fills each line edge to edge and an item may straddle
    a line break — the same way justified body copy behaves. The result is a list
    of lines, each a list of ``(text, fill, bold)`` segments, so one line can
    carry several colours. Separators take ``sep_fill`` to stay neutral between
    differently-tinted items.
    """
    # Flatten to coloured words, with the slash as its own word.
    words = []
    for i, (text, fill, bold) in enumerate(items):
        if i:
            words.append(("/", sep_fill or fill, False))
        words += [(w, fill, bold) for w in text.split()]

    lines, cur, width = [], [], 0
    for w, fill, bold in words:
        add = len(w) + (1 if cur else 0)
        if cur and width + add > per_line:
            lines.append(cur)
            cur, width, add = [], 0, len(w)
        cur.append((f" {w}" if cur else w, fill, bold))
        width += add
    if cur:
        lines.append(cur)

    # Merge neighbouring words that share a colour so we emit fewer tspans.
    merged = []
    for line in lines:
        out = []
        for text, fill, bold in line:
            if out and out[-1][1] == fill and out[-1][2] == bold:
                out[-1] = (out[-1][0] + text, fill, bold)
            else:
                out.append((text, fill, bold))
        merged.append(out)
    return merged


def _fit_title(title, sizes=(62, 56, 50, 44, 38, 33, 29)):
    """Step the display type down until the title fits the measure in ≤3 lines."""
    for size in sizes:
        per_line = max(4, int(AVAIL / (size * EM_BOLD)))
        lines = _wrap(title, per_line)
        if len(lines) <= 3 and all(len(ln) * size * EM_BOLD <= AVAIL for ln in lines):
            return lines, size
    return _wrap(title, per_line, max_lines=3), sizes[-1]


def _plate(
    *,
    bg,
    ink,
    word,
    title,
    subline,
    body_lines,
    foot_lines,
    label,
    body_anchor="bottom",
    chip_segments=None,
    show_wordmark=True,
    foot_right="CINE·BRATS",
    foot_right_same_line=False,
):
    """Draw the shared album-plate: masthead chip, display title, sub-rule line,
    a body block and the foot. Used by both badge kinds so they stay visually
    identical. ``body_anchor`` puts the body hard under the subline ("top") or
    resting on the foot ("bottom"). ``foot_lines`` may be one or two rows.

    ``foot_right_same_line`` puts the profile URL on the same baseline as the
    LAST foot line instead of its own row below them — safe only when that
    combined row stays short (the per-collection plate's single short "FILMS N"
    line). The master plate's foot line can run long (a full score fraction),
    so it keeps the URL on its own row to avoid the two overlapping."""
    # The chip is either a single lens word or, on the master plate, the
    # CineBrats wordmark rendered as coloured segments.
    segs = chip_segments or [(word, bg)]
    chip_text = "".join(t for t, _f in segs)
    chip_w = int(len(chip_text) * (16 * EM_BOLD + 1.5)) + 20
    chip_inner = "".join(f'<tspan fill="{f}">{escape(t)}</tspan>' for t, f in segs)
    name_lines, name_size = _fit_title(title)
    name_svg = "".join(
        f'<text x="{PAD}" y="{206 + i * (name_size + 6)}" font-family="Helvetica,Arial,'
        f'sans-serif" font-size="{name_size}" font-weight="700" fill="{ink}">'
        f"{escape(ln)}</text>"
        for i, ln in enumerate(name_lines)
    )
    name_bottom = 206 + (len(name_lines) - 1) * (name_size + 6) + 26

    # ``subline`` is either a single string, stretched via textLength to fill
    # the row exactly (the master plate's short "CERTIFIED EXPERT IN N…" line),
    # or a list of pre-wrapped lines, rendered naturally left-aligned (the
    # per-collection plate's longer certificate sentence).
    if isinstance(subline, (list, tuple)):
        subline_svg = "".join(
            f'<text x="{PAD}" y="{name_bottom + 26 + i * 19}" font-family="Helvetica,'
            f'Arial,sans-serif" font-size="12.5" font-weight="700" letter-spacing="1.1" '
            f'fill="{ink}">{escape(ln)}</text>'
            for i, ln in enumerate(subline)
        )
    else:
        subline_svg = (
            f'<text x="{PAD}" y="{name_bottom + 26}" font-family="Helvetica,Arial,'
            f'sans-serif" font-size="12.5" font-weight="700" letter-spacing="1.1" '
            f'fill="{ink}" textLength="{AVAIL}" lengthAdjust="spacingAndGlyphs">'
            f"{subline}</text>"
        )

    # The profile URL shares the last tally row's baseline — ONE foot row, on
    # every plate. The master plate's score line is long, so the foot type is
    # sized to what the two strings need: 14px when they fit, smaller when
    # they would meet in the middle, and only if even 11px cannot hold them
    # does the URL drop to its own row. The per-character width (0.56em plus
    # the tracking) was measured off a rendered plate.
    foot_fs = 14.0
    if foot_right_same_line and foot_lines:
        last = re.sub(r"<[^>]+>|&#?\w+;", " ", foot_lines[-1])
        n = len(last) + len(foot_right)

        def _foot_width(fs):
            # The constant is the gap kept between the two strings.
            return n * (fs * 0.56 + 1.2 * fs / 14) + 40

        while _foot_width(foot_fs) > AVAIL and foot_fs > 11:
            foot_fs -= 0.5
        if _foot_width(foot_fs) > AVAIL:
            foot_right_same_line, foot_fs = False, 14.0
    foot_ls = round(1.2 * foot_fs / 14, 2)
    if foot_right_same_line and foot_lines:
        foot_h = 26 * len(foot_lines)
    else:
        foot_h = 26 * (len(foot_lines) + (1 if show_wordmark else 0))
    rule_y = H - 66 - foot_h
    line_h = 21
    if body_anchor == "top":
        first_y = name_bottom + 67  # clears the subline, with a little air
    else:
        first_y = rule_y - 24 - (len(body_lines) - 1) * line_h

    # A body line is either a plain string or a list of ``(text, fill, bold)``
    # segments, so one wrapped line can carry several colours (the summary plate
    # runs its lens groups together in a single flow).
    def _line(ln, y):
        segs = [(ln, ink, False)] if isinstance(ln, str) else ln
        inner = "".join(
            f'<tspan fill="{fill}"'
            + (' font-weight="700"' if bold else "")
            + f">{escape(text)}</tspan>"
            for text, fill, bold in segs
        )
        # xml:space="preserve" so the single spaces that join coloured tspans
        # aren't collapsed away at a segment boundary.
        return (
            f'<text x="{PAD}" y="{y}" xml:space="preserve" '
            f'font-family="Helvetica,Arial,sans-serif" '
            f'font-size="15.5" font-weight="400" letter-spacing=".3" '
            f'fill="{ink}">{inner}</text>'
        )

    body_svg = "".join(
        _line(ln, first_y + i * line_h) for i, ln in enumerate(body_lines)
    )
    # Foot lines are built in code (they carry entities/tspans), so not escaped.
    foot_svg = "".join(
        f'<text x="{PAD}" y="{rule_y + 26 + i * 26}" font-family="Helvetica,Arial,'
        f'sans-serif" font-size="{foot_fs:g}" font-weight="700" letter-spacing="{foot_ls:g}" '
        f'fill="{ink}">{ln}</text>'
        for i, ln in enumerate(foot_lines)
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" '
        f'width="{W}" height="{H}" role="img" aria-label="{escape(label)}">'
        f'<rect width="{W}" height="{H}" fill="{bg}"/>'
        # masthead: short rule, chip, long rule
        f'<rect x="{PAD}" y="52" width="46" height="7" fill="{ink}"/>'
        f'<rect x="{PAD}" y="74" width="{chip_w}" height="26" fill="{ink}"/>'
        f'<text x="{PAD + 10}" y="93" font-family="Helvetica,Arial,sans-serif" '
        f'font-size="16" font-weight="700" letter-spacing="1.5" fill="{bg}">'
        f"{chip_inner}</text>"
        f'<rect x="{PAD}" y="112" width="{AVAIL}" height="4" fill="{ink}"/>'
        f"{name_svg}"
        f'<rect x="{PAD}" y="{name_bottom}" width="{AVAIL}" height="4" fill="{ink}"/>'
        f"{subline_svg}"
        f"{body_svg}"
        # foot: rule, then the tally rows with the wordmark on the last one
        f'<rect x="{PAD}" y="{rule_y}" width="{AVAIL}" height="3" fill="{ink}"/>'
        f"{foot_svg}"
        + (
            # The master plate carries the logo in the masthead instead, so the
            # foot wordmark would just repeat it.
            f'<text x="{W - PAD}" y="{rule_y + 26 + (26 * (len(foot_lines) - 1) if foot_right_same_line and foot_lines else 26 * len(foot_lines))}" text-anchor="end" '
            f'font-family="Helvetica,Arial,sans-serif" font-size="{foot_fs:g}" font-weight="700" '
            f'letter-spacing="{foot_ls:g}" fill="{ink}">{foot_right}</text>'
            if show_wordmark
            else ""
        )
        + "</svg>"
    )


def _film_body(titles, total, title_upper, subline_lines):
    """The film list, printed as long as it fits between the certificate line
    and the foot rule.

    The plate has room for a couple of dozen titles, so it prints up to
    ``MAX_FILMS`` — but a three-line collection name or unusually long titles
    eat into that space, so the list is trimmed to however many lines actually
    clear the subline above it, with the remainder summarized as "AND N MORE".
    The geometry here mirrors ``_plate``'s, which is what places the block.
    """
    name_lines, name_size = _fit_title(title_upper)
    name_bottom = 206 + (len(name_lines) - 1) * (name_size + 6) + 26
    subline_bottom = name_bottom + 26 + (max(subline_lines, 1) - 1) * 19
    rule_y = H - 66 - 26  # one foot row, with the profile URL sharing its line
    room = rule_y - 24 - (subline_bottom + 24)
    max_lines = max(1, room // BODY_LINE_H + 1)

    for n in range(min(MAX_FILMS, len(titles)), 0, -1):
        lines = _wrap(" / ".join(t.upper() for t in titles[:n]), 44)
        if total > n:
            lines.append(f"AND {total - n} MORE…")
        if len(lines) <= max_lines:
            return lines
    return []


def generate_badge(collection, film_titles=None, film_count=None):
    """Return a complete standalone SVG badge for one completed Collection.

    ``film_titles`` / ``film_count`` are passed in so this stays a pure function
    (and so migrations can call it with historical-model instances).
    """
    titles = list(film_titles or [])
    total = film_count if film_count is not None else len(titles)
    lens_slug = (
        collection.lens.slug if getattr(collection, "lens_id", None) else ""
    ) or ""
    plate = palette_for(collection.slug or "collection")
    word = LENS_WORD.get(lens_slug, "COLLECTION")

    subline = _wrap(
        f"THIS CERTIFICATE ASSERTS THAT {MEMBER_PLACEHOLDER} IS A "
        f"CERTIFIED EXPERT IN THIS {word}, HAVING SEEN ALL OF THEIR "
        f"ESSENTIAL FILMS.",
        54,
    )
    body_lines = _film_body(titles, total, collection.name.upper(), len(subline))

    return _plate(
        bg=plate["bg"],
        ink=plate["ink"],
        word=word,
        title=collection.name.upper(),
        subline=subline,
        body_lines=body_lines,
        foot_lines=[f"FILMS &#160;{total}"],
        foot_right=PROFILE_PLACEHOLDER,
        foot_right_same_line=True,
        label=f"CineBrats expert badge — {collection.name}",
    )


def generate_summary_badge(
    member_name,
    slug,
    lens_groups,
    films_seen,
    films_total=None,
    score=None,
    score_max=None,
    profile_url="",
):
    """One plate that sums up EVERYTHING a member has completed — the shareable
    "here's my whole record" badge. Not stored: it's per-member and changes as
    they complete more, so it's rendered on demand.

    Deliberately NOT one of the eight collection plates: the master badge gets its
    own charcoal stock so it reads as the summary of the set rather than a member
    of it. Completed collections are listed under the certified line, GROUPED BY
    LENS with a label and a muted per-lens tint.

    ``lens_groups`` is an ordered list of ``(lens_slug, label, [names])``.
    """
    groups = [(s, lbl, list(names)) for s, lbl, names in lens_groups if names]
    total = sum(len(names) for _s, _l, names in groups)

    # One continuous slash-separated run: each lens LABEL is just another item in
    # the flow (and the only thing tinted), followed by that lens's collections
    # set in the plate's normal ink.
    ink = MASTER_PLATE["ink"]
    items = []
    for lens_slug, label, names in groups:
        items.append((label.upper(), MASTER_LENS_INK.get(lens_slug, ink), True))
        items += [(n.upper(), ink, False) for n in names]
    body_lines = (
        _flow(items, 47, sep_fill=ink) if items else ["NO COLLECTIONS COMPLETED YET"]
    )
    # Never let the list run into the foot — trim to what the plate can hold.
    max_lines = 22
    if len(body_lines) > max_lines:
        body_lines = [*body_lines[: max_lines - 1], f"…AND {total} IN ALL"]

    noun = "COLLECTION" if total == 1 else "COLLECTIONS"
    foot_lines = []
    if score:
        sval = f"{score} OF {score_max}" if score_max else str(score)
        foot_lines.append(f"CINEPHILIA SCORE &#160;{sval}")

    return _plate(
        bg=MASTER_PLATE["bg"],
        ink=MASTER_PLATE["ink"],
        word="CINE·BRATS",
        # The site wordmark itself in the masthead: cream chip, "BRATS" in accent.
        chip_segments=[
            ("CINE", MASTER_PLATE["bg"]),
            ("·", MASTER_PLATE["bg"]),
            ("BRATS", BRAND_ACCENT),
        ],
        title=(member_name or "A CineBrat").upper(),
        subline=f"CERTIFIED EXPERT IN {total} {noun} ON CINEBRATS.COM",
        body_lines=body_lines,
        foot_lines=foot_lines,
        label=f"CineBrats record — {member_name}",
        body_anchor="top",
        show_wordmark=True,
        foot_right=profile_url.upper() if profile_url else "CINE·BRATS",
        # One foot row, like the collection plates (the plate falls back to two
        # rows by itself if the score line and the URL would collide).
        foot_right_same_line=True,
    )


def mint(collection, save=True):
    """(Re)generate ``collection.badge_svg`` from its CURRENT membership.

    The single entry point — call this after any change that alters which films
    a collection contains. Safe to call repeatedly.
    """
    rows = collection.memberships.select_related("film").order_by("film__title")
    titles = [m.film.title for m in rows]
    collection.badge_svg = generate_badge(collection, titles, len(titles))
    if save and collection.pk:
        collection.__class__.objects.filter(pk=collection.pk).update(
            badge_svg=collection.badge_svg
        )
    return collection.badge_svg


_PRINTED_COUNT = re.compile(r"FILMS &#160;(\d+)")
_TEXT = re.compile(r"<text[^>]*>(.*?)</text>", re.S)


def stale():
    """Every collection whose stored art no longer says what its films are, as
    ``(collection, printed_count, actual_count)``. Read-only — the audit behind
    ``mint_badges --check``. ``printed_count`` is None when no art is stored.

    Compared on the plate's TEXT (the film count and every printed line), not
    byte-for-byte, so art whose drawing an editor hand-tuned is not reported.
    """
    from .models import Collection

    out = []
    for c in Collection.objects.select_related("lens").order_by("name"):
        titles = [
            m.film.title
            for m in c.memberships.select_related("film").order_by("film__title")
        ]
        art = c.badge_svg or ""
        fresh = generate_badge(c, titles, len(titles))
        if sorted(_TEXT.findall(art)) != sorted(_TEXT.findall(fresh)):
            m = _PRINTED_COUNT.search(art)
            out.append((c, int(m.group(1)) if m else None, len(titles)))
    return out


def render(collection, member_name="", profile_url=""):
    """The collection's badge art with ``member_name`` struck into the plate.

    The stored art is per-collection; the certified-expert line and the profile
    URL both name whoever is looking at it, so they are substituted here rather
    than baked into the stored SVG.
    """
    # No stored art (a row that predates the field) is drawn from the real
    # films — never from an empty list, which printed "FILMS 0".
    svg = collection.badge_svg or mint(collection, save=False)
    svg = svg.replace(MEMBER_PLACEHOLDER, escape((member_name or "A CINEBRAT").upper()))
    return svg.replace(
        PROFILE_PLACEHOLDER, escape((profile_url or "CINEBRATS.COM").upper())
    )
