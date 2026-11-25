"""Wrong-language and dialect-drift checks for a voice clip's transcript and reply.

The agent speaks Arabic and English only, and every Arabic reply of a Saudi shop is in its
dialect. Three separate findings, each about one text:

  other script   letters of any script but Arabic and Latin (Cyrillic, CJK, Devanagari,
                 Hangul...), or the letters only Persian/Urdu add to the Arabic script: the
                 provider heard or spoke another language.
  wrong language the text's main language is not the one expected. An Arabic reply may keep
                 English brand and model names: Latin words found in `allowed` (the clip's
                 entities and the catalog's names) do not count against it.
  dialect drift  Egyptian words in an Arabic reply of a Gulf/Saudi site: the right language
                 in the wrong dialect, reported apart from language drift.
"""

import re
import unicodedata
from collections.abc import Iterable
from typing import Any

# Letters the Arabic script has only for Persian/Urdu (peh, tcheh, jeh, gaf, keheh, farsi
# yeh...): an Arabic shopper's words never need them.
PERSIAN_LETTERS = frozenset("پچژگکیۀ")
# Words a Gulf speaker does not say and an Egyptian one does (هذا/هذي, متى, أبغى, وش...).
EGYPTIAN_MARKERS = frozenset({
    "دلوقتي", "دلوقت", "عايز", "عايزة", "عايزه", "عاوز", "عاوزة", "إزاي", "ازاي", "كده", "كدا",
    "مش", "بتاع", "بتاعة", "بتاعه", "بتاعك", "بتاعتك", "أوي", "اوي", "ده", "دي", "امتى", "إمتى",
    "بكام", "فين",
})  # fmt: skip
# Latin words a reply in Arabic still writes as they are: units and shop abbreviations.
UNITS = frozenset({
    "gb", "tb", "mb", "mah", "hz", "khz", "w", "mm", "cm", "kg", "g", "sar", "usb", "usb-c",
    "wifi", "wi-fi", "bluetooth", "ssd",
})  # fmt: skip
_WORD = re.compile(r"[^\W\d_]+(?:[-'][^\W\d_]+)*")


def _script(ch: str) -> str:
    if ch in PERSIAN_LETTERS:
        return "persian"
    name = unicodedata.name(ch, "")
    if name.startswith("ARABIC"):
        return "arabic"
    if name.startswith("LATIN"):
        return "latin"
    return name.split(" ")[0].lower() or "unknown"


def other_scripts(text: str) -> list[str]:
    """Scripts in the text's letters other than Arabic and Latin, e.g. ["cyrillic"]."""
    found = {_script(ch) for ch in text if ch.isalpha()}
    return sorted(found - {"arabic", "latin"})


def allowed_terms(terms: Iterable[str]) -> frozenset[str]:
    """The Latin words of the given names, lower case (entities, brands, product names)."""
    words = {w.lower() for term in terms for w in _WORD.findall(term)}
    return frozenset(words) | UNITS


def check(text: str, expected: str, allowed: frozenset[str] = UNITS) -> dict[str, Any]:
    """One text against the language it should be in (`ar`, `en`, or `mixed`: either).

    `main` is the language with more words, Latin words in `allowed` left out of the count;
    `wrong` says the text holds another script, or its main language is not `expected`.
    An empty text is not wrong: there was nothing to judge (`main` is None).
    """
    words = _WORD.findall(text)
    arabic = [w for w in words if all(_script(c) == "arabic" for c in w)]
    latin = [w for w in words if all(_script(c) == "latin" for c in w)]
    stray = [w for w in latin if w.lower() not in allowed]
    others = other_scripts(text)
    main = None
    if arabic or latin:
        main = "ar" if len(arabic) >= len(stray if expected == "ar" else latin) else "en"
    wrong = bool(others) or (expected in ("ar", "en") and main is not None and main != expected)
    return {
        "main": main,
        "other_scripts": others,
        "stray_latin": stray if expected == "ar" else [],
        "wrong": wrong,
    }


def egyptian_words(text: str) -> list[str]:
    """The Egyptian marker words in an Arabic text (with a leading "و", and, too)."""
    found = []
    for word in _WORD.findall(text):
        bare = word[1:] if word.startswith("و") and word[1:] in EGYPTIAN_MARKERS else word
        if bare in EGYPTIAN_MARKERS:
            found.append(word)
    return found
