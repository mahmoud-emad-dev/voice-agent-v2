"""Text normalization and tokens for lexical retrieval, with identifiers kept whole.

Arabic normalization is a retrieval knob, not a fixed rule: each option can be switched off
in a NormalizationProfile and measured on the dev set. What it must never do is break an
identifier: "NB-PH-001", "S23", "512GB" and "WH-1000XM4" stay one token (lower-cased), and
their parts are added next to them so "512 GB" and "512GB" still meet.
"""

import re
import unicodedata
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, ConfigDict

# Harakat, dagger alef and tatweel; the range stops before the Arabic digits at U+0660.
_DIACRITICS = re.compile("[\u064b-\u065f\u0670\u0640]")
_ACCENTS = re.compile("[\u0300-\u036f]")  # on Latin letters, once taken apart
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
# A token: letters/digits, possibly joined by "-", "." or "+" ("usb-c", "2.5", "wi-fi", "s23+").
_TOKEN = re.compile(r"\w+(?:[-.+]\w+)*\+?")
_HAS_DIGIT = re.compile(r"\d")
_PARTS = re.compile(r"[^\W\d_]+|\d+(?:\.\d+)?")
# Light prefixes: the article and the conjunction/preposition letters fused to it.
_PREFIXES = ("وال", "بال", "كال", "فال", "لل", "ال")
_SUFFIXES = ("ات", "ين", "ون", "ه")  # noqa: RUF001
# Unit words shoppers write in either language, folded to one spelling.
UNITS = {
    "جيجا": "gb", "جيجابايت": "gb", "جيجابايت.": "gb", "جيقا": "gb", "قيقا": "gb", "giga": "gb",
    "gigabyte": "gb", "تيرا": "tb", "تيرابايت": "tb", "terabyte": "tb",
    "بوصه": "in", "انش": "in", "انشات": "in", "inch": "in", "inches": "in",
    "واط": "w", "watt": "w", "watts": "w", "مللي": "mah", "ملي": "mah",
    "ميجابكسل": "mp", "ميغابكسل": "mp", "megapixel": "mp", "هرتز": "hz",
}  # fmt: skip


class NormalizationProfile(BaseModel):
    """One named set of normalization choices. Changing it requires rebuilding the index."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = "ar_v1"
    fold_letters: bool = True  # alef forms, alef maqsura, taa marbuta, hamza seats
    strip_diacritics: bool = True
    latin_digits: bool = True
    light_stem: Literal["none", "prefix", "prefix_suffix"] = "prefix"
    fold_units: bool = True
    # Drop common question words ("what", "is", "the", "كيف", "هل"): on prose units (help
    # pages) they otherwise decide which section an unrelated question lands on. Off for
    # catalogs, whose short texts were tuned with them.
    stop_words: Literal["none", "common_v1"] = "none"


# Function words of questions, English and Arabic (letters as `normalize` folds them).
_STOP_WORDS = frozenset(
    """a an the is are was were be been am do does did can could should would will i me my you
    your we our it its this that these those of in on at to for from with by about as and
    or but if so not no what which who whom whose when where why how there here في من على
    الي عن ما ماذا هل كيف كم متي اين لماذا هو هي هم انا انت انتم نحن هذا هذه ذلك تلك التي
    الذي ان او و ثم لا لم لن مع عند كان يكون ازاي ايه فين امتي ليه""".split()  # noqa: SIM905
)


# Model words as Arabic speakers write them (after letter folding), read as the English words
# product names use: "ايفون 17 برو ماكس", "بوز الترا الجيل الثاني" ("Ultra ... (2nd Gen)").
MODEL_WORDS = {
    "برو": "pro", "ماكس": "max", "الترا": "ultra", "ميني": "mini", "بلس": "plus",
    "لايت": "lite", "سبورت": "sport", "الجيل": "gen", "الاول": "1st", "الثاني": "2nd",
    "الثالث": "3rd", "الرابع": "4th",
}  # fmt: skip


def normalize(text: str, profile: NormalizationProfile | None = None) -> str:
    """Lower-case text with the profile's letter, diacritic and digit folding applied."""
    profile = profile or _DEFAULT
    # Every search compares the same few hundred names and aliases again.
    return _short(text, profile) if len(text) <= _SHORT else _normalized(text, profile)


def _normalized(text: str, profile: NormalizationProfile) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    if not text.isascii():  # "Véla" is the shop's "Vela"; Arabic marks are folded below
        text = unicodedata.normalize("NFC", _ACCENTS.sub("", unicodedata.normalize("NFD", text)))
    if profile.strip_diacritics:
        text = _DIACRITICS.sub("", text)
    if profile.fold_letters:
        text = re.sub("[أإآٱ]", "ا", text).replace("ة", "ه").replace("ى", "ي")  # noqa: RUF001
        text = text.replace("ؤ", "و").replace("ئ", "ي")
    if profile.latin_digits:
        text = text.translate(_ARABIC_DIGITS)
    return text


_DEFAULT = NormalizationProfile()
_SHORT = 80
_short = lru_cache(maxsize=16_384)(_normalized)


def is_identifier(token: str) -> bool:
    """A model number, size or SKU: something with a digit in it ("s23", "512gb", "nb-ph-001")."""
    return bool(_HAS_DIGIT.search(token))


def _stem(word: str, mode: str) -> str:
    if mode == "none" or is_identifier(word) or word.isascii():
        return word
    for prefix in _PREFIXES:
        if word.startswith(prefix) and len(word) - len(prefix) >= 3:
            word = word[len(prefix) :]
            break
    if mode == "prefix_suffix":
        for suffix in _SUFFIXES:
            if word.endswith(suffix) and len(word) - len(suffix) >= 3:
                return word[: -len(suffix)]
    return word


def tokens(text: str, profile: NormalizationProfile | None = None) -> list[str]:
    """Index/query tokens: normalized words, identifiers whole plus their parts."""
    profile = profile or NormalizationProfile()
    out: list[str] = []
    for raw in _TOKEN.findall(normalize(text, profile)):
        if profile.stop_words == "common_v1" and raw in _STOP_WORDS:
            continue
        if profile.fold_units and raw in UNITS:
            out.append(UNITS[raw])
            continue
        if profile.fold_letters and raw in MODEL_WORDS:
            out.append(MODEL_WORDS[raw])
            continue
        if not is_identifier(raw) and not any(c in raw for c in "-.+"):
            out.append(_stem(raw, profile.light_stem))
            continue
        out.append(raw)
        parts = _PARTS.findall(raw)
        if len(parts) > 1:  # single letters ("s" of "s23") would match too much
            parts = [p for p in parts if len(p) > 1 or p.isdigit()]
            out.extend(UNITS.get(p, p) if profile.fold_units else p for p in parts)
    return out
