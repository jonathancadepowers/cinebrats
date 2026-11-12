"""Shareable profile score card — a 1200x630 PNG rendered with Pillow.

This is the growth engine: a public profile's OG:image points here, so pasting
a profile link into social / chat unfurls into a branded score card. Rendered
server-side (no headless browser) and cached by score version in the view.
"""

from __future__ import annotations

import contextlib
import io
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

_FONTS = Path(__file__).resolve().parent / "fonts"

W, H = 1200, 630
PAD = 74

# Palette — the site's cinematic look (warm near-black ground, warm off-white ink).
BG = (23, 20, 16)
CANVAS = (244, 239, 230)
MUTED = (163, 155, 141)
FAINT = (70, 64, 55)
ACCENT = (183, 45, 45)  # brand red, nudged brighter to read on the dark ground
GOAL = (46, 138, 122)  # coverage green


@lru_cache(maxsize=64)
def _mono(size, semibold=False):
    name = "IBMPlexMono-SemiBold.ttf" if semibold else "IBMPlexMono-Regular.ttf"
    return ImageFont.truetype(str(_FONTS / name), size)


@lru_cache(maxsize=64)
def _archivo(size, weight="Bold"):
    f = ImageFont.truetype(str(_FONTS / "Archivo-Variable.ttf"), size)
    with contextlib.suppress(OSError):
        f.set_variation_by_name(weight)
    return f


def _tracked(draw, xy, text, font, fill, tracking):
    """Draw left-anchored text with letter-spacing (Pillow has no native tracking).
    Returns the total advance width."""
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill, anchor="la")
        x += draw.textlength(ch, font=font) + tracking
    return x - tracking - xy[0]


def _tracked_width(draw, text, font, tracking):
    return sum(draw.textlength(ch, font=font) + tracking for ch in text) - tracking


def _count(n) -> str:
    """A whole number as the cards print it: thousands separated."""
    return f"{int(n):,}"


def render_card(data: dict) -> bytes:
    """data: name, score, pct (int %), films, collections,
    slug, decades (list of {'pct': int|None})."""
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    # hairline frame + accent left edge (poster-ish)
    d.rectangle([0, 0, 9, H], fill=ACCENT)

    # --- wordmark (top-left) ------------------------------------------------
    wm = _archivo(34, "ExtraBold")
    x = PAD
    x += _tracked(d, (x, PAD), "CINE", wm, CANVAS, 2)
    x += 2
    x += _tracked(d, (x, PAD), "·", wm, ACCENT, 2)
    x += 2
    _tracked(d, (x, PAD), "BRATS", wm, CANVAS, 2)

    # monogram badge (top-right) — the owner's initial in a ringed circle
    r = 34
    cx, cy = W - PAD - r, PAD + r - 8
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=FAINT, width=2)
    initial = (data["name"].strip()[:1] or "?").upper()
    d.text((cx, cy - 2), initial, font=_archivo(38, "Bold"), fill=CANVAS, anchor="mm")

    # --- identity block -----------------------------------------------------
    name = data["name"].upper()
    name_font = _archivo(72, "ExtraBold")
    # shrink the name to fit if it's long
    while d.textlength(name, font=name_font) > W - 2 * PAD and name_font.size > 40:
        name_font = _archivo(name_font.size - 4, "ExtraBold")
    d.text((PAD, 182), name, font=name_font, fill=CANVAS, anchor="la")

    # --- score (left) + % of canon (right) ----------------------------------
    base = 405  # shared baseline for the two big figures
    d.text(
        (PAD, base),
        str(data["score"]),
        font=_archivo(108, "ExtraBold"),
        fill=CANVAS,
        anchor="ls",
    )
    _tracked(d, (PAD, base + 18), "CINEPHILIA SCORE", _mono(23), MUTED, 3)

    # right-aligned "%" hook
    pct = f"{data['pct']}%"
    pf = _archivo(108, "ExtraBold")
    pw = d.textlength(pct, font=pf)
    d.text((W - PAD - pw, base), pct, font=pf, fill=ACCENT, anchor="ls")
    lab = "OF THE CANON SEEN"
    lw = _tracked_width(d, lab, _mono(23), 3)
    _tracked(d, (W - PAD - lw, base + 18), lab, _mono(23), MUTED, 3)

    # --- stats line ---------------------------------------------------------
    f_n, c_n = data["films"], data["collections"]
    bits = [
        f"{_count(f_n)} FILM{'' if f_n == 1 else 'S'} SEEN",
        f"{_count(c_n)} COLLECTION{'' if c_n == 1 else 'S'} COMPLETED",
    ]
    _tracked(d, (PAD, 476), "   ·   ".join(bits), _mono(22), MUTED, 2)

    # --- decades coverage strip ---------------------------------------------
    decs = data.get("decades") or []
    if decs:
        gap = 6
        cw = min(46, (W - 2 * PAD - gap * (len(decs) - 1)) // max(1, len(decs)))
        ch = 22
        sy = 518
        sx = PAD
        for dec in decs:
            p = dec.get("pct")
            if p is None:
                col = FAINT
            else:
                t = p / 100.0
                col = tuple(int(FAINT[i] + (GOAL[i] - FAINT[i]) * t) for i in range(3))
            d.rectangle([sx, sy, sx + cw, sy + ch], fill=col)
            sx += cw + gap

    # --- url (bottom) -------------------------------------------------------
    _tracked(d, (PAD, 562), f"cinebrats.com/{data['slug']}", _mono(24, True), CANVAS, 1)

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


# --- Instagram share card (portrait 1080x1350) ------------------------------
# A deliberately simpler, message-forward card for an Instagram feed post: the
# whole pitch is baked into the image (Instagram can't pre-fill a caption from a
# web share), so the image alone carries the hook.
IW, IH = 1080, 1350
IPAD = 96


def _draw_wrapped_rich(d, x, y, tokens, reg, emph, reg_fill, emph_fill, max_w, line_h):
    """Draw word-wrapped text where each token is ``(word, emphasized?)``.
    Emphasized words use the ``emph`` font + ``emph_fill``. Returns the y after
    the last line."""
    space_w = d.textlength(" ", font=reg)
    lines, cur, cur_w = [], [], 0.0
    for word, is_emph in tokens:
        f = emph if is_emph else reg
        ww = d.textlength(word, font=f)
        add = ww if not cur else space_w + ww
        if cur and cur_w + add > max_w:
            lines.append(cur)
            cur, cur_w = [], 0.0
            add = ww
        cur.append((word, is_emph))
        cur_w += add
    if cur:
        lines.append(cur)
    cy = y
    for line in lines:
        cx = x
        for i, (word, is_emph) in enumerate(line):
            f = emph if is_emph else reg
            if i:
                cx += space_w
            d.text(
                (cx, cy),
                word,
                font=f,
                fill=emph_fill if is_emph else reg_fill,
                anchor="la",
            )
            cx += d.textlength(word, font=f)
        cy += line_h
    return cy


def render_instagram_card(data: dict) -> bytes:
    """data: films, canon_total, score (all pre-formatted strings), slug."""
    img = Image.new("RGB", (IW, IH), BG)
    d = ImageDraw.Draw(img)

    # accent left edge
    d.rectangle([0, 0, 11, IH], fill=ACCENT)

    # --- wordmark (top-left) ------------------------------------------------
    wm = _archivo(40, "ExtraBold")
    x = IPAD
    x += _tracked(d, (x, IPAD), "CINE", wm, CANVAS, 2)
    x += 3
    x += _tracked(d, (x, IPAD), "·", wm, ACCENT, 2)
    x += 3
    _tracked(d, (x, IPAD), "BRATS", wm, CANVAS, 2)

    max_w = IW - 2 * IPAD

    # --- headline: "I'M A FILM DORK." (period in accent) --------------------
    head = "I'M A FILM DORK"
    hf = _archivo(118, "ExtraBold")
    while d.textlength(head + ".", font=hf) > max_w and hf.size > 60:
        hf = _archivo(hf.size - 4, "ExtraBold")
    hy = 505
    d.text((IPAD, hy), head, font=hf, fill=CANVAS, anchor="la")
    d.text(
        (IPAD + d.textlength(head, font=hf), hy), ".", font=hf, fill=ACCENT, anchor="la"
    )

    # --- body: the pitch, with the figures emphasized in accent -------------
    reg = _archivo(48, "Medium")
    emph = _archivo(48, "ExtraBold")
    tokens = [
        ("I've", False),
        ("seen", False),
        (str(data["films"]), True),
        ("of", False),
        ("the", False),
        (str(data["canon_total"]), True),
        ("greatest", False),
        ("films", False),
        ("of", False),
        ("all", False),
        ("time.", False),
        ("My", False),
        ("Cinephilia", False),
        ("Score", False),
        ("is", False),
        (f"{data['score']}.", True),
    ]
    _draw_wrapped_rich(
        d, IPAD, hy + 190, tokens, reg, emph, MUTED, CANVAS, max_w, line_h=66
    )

    # --- url (bottom) -------------------------------------------------------
    _tracked(
        d,
        (IPAD, IH - IPAD - 34),
        f"cinebrats.com/{data['slug']}",
        _mono(30, True),
        CANVAS,
        1,
    )

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()
