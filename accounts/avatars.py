"""The CineBrats avatar set — genre-film icons in the house monoline style.

Single source of truth: each entry is a slug, a human label, and the INNER SVG
markup (paths/circles only). The outer ``<svg>`` wrapper is added by the
``avatar_svg`` template tag so every avatar inherits the same size/stroke/color
as the original top-bar ghost (``fill:none; stroke:currentColor``). Filled detail
(eyes, sparks) sets ``fill="currentColor" stroke="none"`` inline.

Add an avatar by appending here — no migration needed (the model field is a plain
CharField validated against these slugs in the settings view)."""

# slug, label, inner-SVG. Ordered as shown in the picker.
AVATARS = [
    (
        "ghost",
        "Ghost",
        '<path d="M5 20V11a7 7 0 0 1 14 0v9l-2.3-1.6-2.3 1.6-2.4-1.6-2.4 1.6-2.3-1.6z"/>'
        '<circle cx="9.7" cy="11.2" r=".9" fill="currentColor" stroke="none"/>'
        '<circle cx="14.3" cy="11.2" r=".9" fill="currentColor" stroke="none"/>',
    ),
    (
        "saucer",
        "Flying Saucer",
        '<ellipse cx="12" cy="13.8" rx="9" ry="3"/>'
        '<path d="M8 12a4 4 0 0 1 8 0"/>'
        '<circle cx="8" cy="16.6" r=".7" fill="currentColor" stroke="none"/>'
        '<circle cx="12" cy="17" r=".7" fill="currentColor" stroke="none"/>'
        '<circle cx="16" cy="16.6" r=".7" fill="currentColor" stroke="none"/>',
    ),
    (
        "rocket",
        "Rocket",
        '<path d="M12 2.5c2.8 2.2 4 5.2 4 8.5V15H8v-3.5c0-3.3 1.2-6.3 4-8.5z"/>'
        '<circle cx="12" cy="9" r="1.7"/>'
        '<path d="M8 13.2c-1.7.6-2.6 2-2.6 4 1.5 0 2.5-.5 2.6-1.6"/>'
        '<path d="M16 13.2c1.7.6 2.6 2 2.6 4-1.5 0-2.5-.5-2.6-1.6"/>'
        '<path d="M10.4 17.5c.4 1.6 1.6 3.5 1.6 3.5s1.2-1.9 1.6-3.5"/>',
    ),
    (
        "robot",
        "Robot",
        '<rect x="5" y="8" width="14" height="11" rx="2"/>'
        '<path d="M12 8V5"/><circle cx="12" cy="4" r="1"/>'
        '<circle cx="9.3" cy="13" r="1.1" fill="currentColor" stroke="none"/>'
        '<circle cx="14.7" cy="13" r="1.1" fill="currentColor" stroke="none"/>'
        '<path d="M9 16.3h6"/>',
    ),
    (
        "planet",
        "Ringed Planet",
        '<circle cx="12" cy="12" r="5.5"/>'
        '<ellipse cx="12" cy="12" rx="10.5" ry="3.2" transform="rotate(-22 12 12)"/>',
    ),
    (
        "alien",
        "Alien",
        '<path d="M12 3c4 0 6.5 2.6 6.5 6 0 4.2-3.5 8.2-6.5 11.5C9 17.2 5.5 13.2 5.5 9 5.5 5.6 8 3 12 3z"/>'
        '<ellipse cx="9.4" cy="10.6" rx="1.4" ry="2.5" transform="rotate(30 9.4 10.6)" fill="currentColor" stroke="none"/>'
        '<ellipse cx="14.6" cy="10.6" rx="1.4" ry="2.5" transform="rotate(-30 14.6 10.6)" fill="currentColor" stroke="none"/>',
    ),
    (
        "skull",
        "Skull",
        '<path d="M12 3c4.4 0 7 3 7 7 0 2.3-1 3.9-2 4.8V17a1 1 0 0 1-1 1v1.5h-8V18a1 1 0 0 1-1-1v-2.2C6 13.9 5 12.3 5 10c0-4 2.6-7 7-7z"/>'
        '<circle cx="9" cy="10.6" r="1.6" fill="currentColor" stroke="none"/>'
        '<circle cx="15" cy="10.6" r="1.6" fill="currentColor" stroke="none"/>'
        '<path d="M12 13l-.9 1.6h1.8z" fill="currentColor" stroke="none"/>'
        '<path d="M10 18v1.5M12 18v1.5M14 18v1.5"/>',
    ),
    (
        "pumpkin",
        "Jack-o'-Lantern",
        '<path d="M12 6.5c-4 0-6.8 2.9-6.8 6.5S8 19 12 19s6.8-2.4 6.8-6-2.8-6.5-6.8-6.5z"/>'
        '<path d="M12 6.5V4c.9-1 2.3-1 3.2 0"/>'
        '<path d="M9 11.3l2.2 1.4-2.2.6z" fill="currentColor" stroke="none"/>'
        '<path d="M15 11.3l-2.2 1.4 2.2.6z" fill="currentColor" stroke="none"/>'
        '<path d="M8.5 15l1.5.4 1-.9 1 .9 1-.9 1 .9 1.5-.4" />',
    ),
    (
        "monster",
        "Monster",
        '<path d="M5.5 20V9.5a6.5 6.5 0 0 1 13 0V20z"/>'
        '<path d="M5.5 9.5h13"/>'
        '<path d="M3 12h2.5M18.5 12h2.5"/>'
        '<circle cx="9.5" cy="13" r="1" fill="currentColor" stroke="none"/>'
        '<circle cx="14.5" cy="13" r="1" fill="currentColor" stroke="none"/>'
        '<path d="M8.5 16.5h7"/>',
    ),
    (
        "cowboy",
        "Cowboy Hat",
        '<path d="M3.5 15.2c2.8 1.6 6 2.3 8.5 2.3s5.7-.7 8.5-2.3"/>'
        '<path d="M6 14.3c-1.4-.2-2.5-.7-2.5-1.6C6.5 13 6.8 11 7.4 8.7 7.9 6.7 9.2 6 12 6s4.1.7 4.6 2.7'
        'c.6 2.3.9 4.3 3.9 4-.0 .9-1.1 1.4-2.5 1.6"/>'
        '<path d="M7.5 13.4c2.7.7 6.3.7 9 0"/>',
    ),
    (
        "sheriff",
        "Sheriff Star",
        '<path d="M12 3.2l2 4.1 4.5.4-3.4 3 1 4.4L12 12.6 7.9 15.1l1-4.4-3.4-3 4.5-.4z"/>'
        '<circle cx="12" cy="9.2" r="1.3"/>',
    ),
    (
        "revolver",
        "Six-Shooter",
        '<path d="M6 8.5h13.5v2.2H11"/>'
        '<circle cx="8.6" cy="10" r="2.3"/>'
        '<path d="M7.4 12.1l-1.4 4.4h2.4l1.1-3.4"/>'
        '<path d="M11 10.7v1.6h2"/>',
    ),
    (
        "fedora",
        "Fedora",
        '<path d="M3 15.8c2.8 1.4 15.2 1.4 18 0"/>'
        '<path d="M6.3 15c-.6-1.6-1-2.2.4-6C7.6 6.6 9.2 6 12 6s4.4.6 5.3 3c1.4 3.8 1 4.4.4 6"/>'
        '<path d="M7 12.6c2 .8 8 .8 10 0"/>'
        '<path d="M8.2 9c1.5-1 6.1-1 7.6 0"/>',
    ),
    (
        "eyeball",
        "Eyeball",
        '<circle cx="12" cy="12" r="8.5"/>'
        '<circle cx="14.3" cy="10.1" r="3"/>'
        '<circle cx="14.3" cy="10.1" r="1.3" fill="currentColor" stroke="none"/>'
        '<path d="M4.5 14.5c1.2.6 2.4.8 3.6.6M4 11.4c1 .1 1.9 0 2.8-.4"/>',
    ),
    (
        "tombstone",
        "Tombstone",
        '<path d="M6 20.5V11a6 6 0 0 1 12 0v9.5"/>'
        '<path d="M4 20.5h16"/>'
        '<path d="M12 6.5v4M10 8.2h4"/>',
    ),
    (
        "cactus",
        "Cactus",
        '<path d="M10.5 20.5V8a1.5 1.5 0 0 1 3 0v12.5"/>'
        '<path d="M10.5 14.5H9a1.5 1.5 0 0 1-1.5-1.5V10.8"/>'
        '<path d="M13.5 12.5H15a1.5 1.5 0 0 0 1.5-1.5V8.8"/>'
        '<path d="M8.3 20.5h7.4"/>',
    ),
    (
        "sword",
        "Sword",
        '<path d="M12 3l1.3 2.2v8.3h-2.6V5.2z"/>'
        '<path d="M8 14.2h8"/>'
        '<path d="M12 14.2V18"/>'
        '<circle cx="12" cy="19.3" r="1.2"/>',
    ),
]

AVATAR_SLUGS = [slug for slug, _label, _svg in AVATARS]
DEFAULT_AVATAR = "ghost"
_INNER = {slug: svg for slug, _label, svg in AVATARS}

# Per-icon centering nudges (viewBox user units) so each glyph's visual bounding
# box sits at the (12,12) center — measured with getBBox. The template tag wraps
# the icon in a translate group. Keeps the paths readable while rendering centered
# (top-bar badge, picker, feeds). Icons already centered are omitted.
CENTER_OFFSETS = {
    "saucer": (0, -0.85),
    "robot": (0, -0.5),
    "skull": (0, 0.75),
    "pumpkin": (0, 0.87),
    "monster": (0, 0.5),
    "sheriff": (0, 2.85),
    "revolver": (-0.75, -0.1),
    "fedora": (0, 0.57),
    "tombstone": (0, -0.75),
    "cactus": (0, -1.5),
    "rocket": (0, 0.25),
    "alien": (0, 0.25),
    "cowboy": (0, 0.25),
    "sword": (0, 0.25),
}


def inner(slug):
    """The inner SVG markup for ``slug`` (falls back to the default ghost)."""
    return _INNER.get(slug) or _INNER[DEFAULT_AVATAR]


def offset(slug):
    """The (dx, dy) centering nudge for ``slug`` — (0, 0) if none."""
    return CENTER_OFFSETS.get(slug, (0, 0))


def is_valid(slug):
    return slug in _INNER
