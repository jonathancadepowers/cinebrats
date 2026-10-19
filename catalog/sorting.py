"""Sort keys for collection names.

Two rules the raw name can't express on its own:

* **A leading article is not part of the name.** "The Award Winners" files
  under A, the way a library catalogue does it. ``_LEADING_ARTICLES`` covers
  English plus the Romance/Germanic/Scandinavian articles that reach English
  film titling. A one-word name is never reduced to nothing.
* **An Auteur collection is a person, and people file by family name.**
  "Martin Scorsese" sorts under S. Particles travel with the surname
  ("Lars von Trier" -> "von Trier"), suffixes do not ("Jr."), and the handful
  of auteurs whose family name comes FIRST are named outright, because no
  rule can read that off the string.

Keys are accent-folded with NFD so "Pedro Almodóvar" lands between "Allen"
and "Altman" rather than after Z. NFD and not NFKD: the compatibility form
rewrites characters the canon actually uses (it turns "8½" into "81").
"""

import re
import unicodedata

# Stripped from the front of a Movement/List name. A library catalogue accepts
# the odd false positive here ("Los Angeles …" filing under A) in exchange for
# every "The …" filing where a reader looks for it.
_LEADING_ARTICLES = frozenset(
    {
        # English
        "a",
        "an",
        "the",
        # French
        "le",
        "la",
        "les",
        "un",
        "une",
        "des",
        "du",
        # Spanish
        "el",
        "los",
        "las",
        "unos",
        "unas",
        # Italian
        "il",
        "lo",
        "i",
        "gli",
        "uno",
        # German
        "der",
        "die",
        "das",
        "ein",
        "eine",
        "den",
        "dem",
        # Dutch
        "de",
        "het",
        "een",
        # Portuguese
        "o",
        "os",
        "as",
        "um",
        "uma",
        # Scandinavian
        "en",
        "et",
        "ett",
        "det",
    }
)

# Lower-cased particles that belong to the surname, not the given name.
_SURNAME_PARTICLES = frozenset(
    {
        "van",
        "von",
        "de",
        "del",
        "della",
        "der",
        "den",
        "di",
        "da",
        "dos",
        "du",
        "la",
        "le",
        "ten",
        "ter",
        "af",
        "al",
        "bin",
        "ibn",
        "st",
        "st.",
    }
)

# Trailing tokens that are not the family name.
_NAME_SUFFIXES = frozenset({"jr", "jr.", "sr", "sr.", "i", "ii", "iii", "iv"})

# Auteurs whose FAMILY NAME COMES FIRST. Nothing in the string says so — a
# Korean name and an English one are both "Word Word Word" — so they are
# listed. Add a name here when its collection joins the canon.
_FAMILY_NAME_FIRST = {
    "bong joon ho": "Bong",
    "wong kar-wai": "Wong",
    "hou hsiao-hsien": "Hou",
    "park chan-wook": "Park",
    "zhang yimou": "Zhang",
    "kim ki-duk": "Kim",
    "edward yang": "Yang",
    "tsai ming-liang": "Tsai",
    "jia zhangke": "Jia",
}


def _fold(text):
    """Lower-cased and accent-stripped, for comparing."""
    decomposed = unicodedata.normalize("NFD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def _strip_article(name):
    parts = name.split()
    # Never reduce a name to nothing: "The" on its own stays "The".
    if len(parts) > 1 and _fold(parts[0]) in _LEADING_ARTICLES:
        return " ".join(parts[1:])
    return name


def person_sort_key(name):
    """ "Martin Scorsese" -> "scorsese martin". Family name first, then the rest,
    so two directors sharing a surname still order sensibly."""
    folded_full = _fold(name).strip()
    first = _FAMILY_NAME_FIRST.get(folded_full)
    if first:
        return f"{_fold(first)} {folded_full}".strip()

    parts = [p for p in name.split() if p]
    if len(parts) < 2:
        return folded_full

    # Drop a trailing suffix ("Jr."), then walk back over any particles so the
    # whole surname travels together.
    end = len(parts)
    if _fold(parts[end - 1]) in _NAME_SUFFIXES:
        end -= 1
    if end < 1:
        return folded_full
    start = end - 1
    while start > 0 and _fold(parts[start - 1]) in _SURNAME_PARTICLES:
        start -= 1
    if start == 0:  # all particles — treat the name as written
        return folded_full

    surname = " ".join(parts[start:end])
    rest = " ".join(parts[:start] + parts[end:])
    return _fold(f"{surname} {rest}").strip()


def collection_sort_key(name, lens_slug=""):
    """The string a collection alphabetises by.

    Auteur collections are people and file by family name; everything else
    files by its name with a leading article set aside.
    """
    if lens_slug == "auteurs":
        return person_sort_key(name)
    key = _fold(_strip_article(name or "")).strip()
    # A key that is only punctuation/digits still has to compare as a string;
    # collapse runs of whitespace so " The  Thing" and "The Thing" agree.
    return re.sub(r"\s+", " ", key)


def film_sort_key(title):
    """The string a film title alphabetises by.

    The same rule the canon's collection names follow: a leading article is
    not part of the name, so "The Third Man" files under T-h-i-r-d. Shared so
    /logger's editor and the canon cannot end up with two alphabets.
    """
    return collection_sort_key(title or "")
