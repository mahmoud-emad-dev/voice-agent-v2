"""Which product a visitor's words name, however a model name is spelled, spoken or heard.

"سوني إكس إم ستة", "sony xm 6" and "WH-1000XM6" are one product. Names and words are brought
to the same tokens (letter names joined to codes, number words to digits, the site's spellings
of brands and lines) and compared as sets. The rules are conservative, because a wrong product
is worse than a question: every model code or number said must be in the name, so another
generation never stands in for the one asked for, and several equal candidates are returned
as several.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from vagent.application.retrieval.text import MODEL_WORDS, UNITS, normalize
from vagent.domain.catalog import Product

_TOKEN = re.compile(r"[a-z\d]+(?:[-.][a-z\d]+)*\+?|[^\W\d_a-z]+|\d+")
# Latin letters as Arabic speakers (and speech recognition) write their names. "ال", "اي" and
# "ان" are left out: they are ordinary words far more often.
_LETTERS = {
    "اكس": "x", "ام": "m", "اتش": "h", "دبليو": "w", "اف": "f", "بي": "b", "سي": "c",
    "دي": "d", "اس": "s", "جي": "g", "كيو": "q", "تي": "t", "في": "v", "ار": "r",
}  # fmt: skip
_NUMBERS = {
    "واحد": 1, "اثنين": 2, "ثلاثه": 3, "ثلاث": 3, "اربعه": 4, "اربع": 4, "خمسه": 5, "خمس": 5,
    "سته": 6, "ست": 6, "سبعه": 7, "سبع": 7, "ثمانيه": 8, "ثمان": 8, "تسعه": 9, "تسع": 9,
    "عشره": 10, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10,
}  # fmt: skip
_TENS = {"عشرين": 20, "ثلاثين": 30, "اربعين": 40, "خمسين": 50, "twenty": 20, "thirty": 30}
_WORDS = MODEL_WORDS | {
    "generation": "gen", "جيل": "gen", "first": "1st", "second": "2nd", "third": "3rd",
    "fourth": "4th", "اولترا": "ultra", "الترا": "ultra", "بلاس": "plus", "اير": "air",
}  # fmt: skip
_IGNORED = {"the", "a", "an", "and", "with", "for", "of", "in", "or", "to"}
_IGNORED |= {"من", "مع", "في", "او", "على", "عن"}
_SIZE = re.compile(r"\d+(gb|tb|mah|wh|w|hz|mm|cm|in|mp|ml|g|k)")
_CODE_LETTERS = 3
_NEAR = 5  # generations: further away is another line that shares the letter
_ORDINAL = re.compile(r"\d(st|nd|rd|th)")


@dataclass(frozen=True)
class _Name:
    product: Product
    tokens: frozenset[str]
    models: frozenset[tuple[str, int]]  # each line and number in it: ("iphone", 16), ("xm", 6)


class ProductNames:
    def __init__(
        self,
        products: Iterable[Product],
        spellings: Mapping[str, str],
        kinds: Iterable[str],
    ) -> None:
        """`spellings`: the site's other words for a word of its product names (normalized);
        `kinds`: words for kinds of product ("headphones"), which never identify one."""
        self.spellings = {normalize(k): normalize(v) for k, v in spellings.items()}
        self._names = []
        for p in products:
            en, ar = self._tokens(p.name.en), self._tokens(p.name.ar)
            models = frozenset([*_models(en), *_models(ar)])
            self._names.append(_Name(p, frozenset(en + ar), models))
        self._vocabulary = {t for n in self._names for t in n.tokens}
        self._long_words = [
            t for t in self._vocabulary if len(t) >= 5 and not any(c.isdigit() for c in t)
        ]
        self._kinds = {w for kind in kinds for w in self._tokens(kind)} - set(_WORDS.values())
        self._brands = {t for p in products for t in self._tokens(p.brand.replace("-", " "))}

    def named(self, text: str) -> list[Product]:
        """The product the text names; several when it fits several equally; none when it
        names no product, or a model the shop does not have."""
        said = self._said(text)
        codes = {t for t in said if any(c.isdigit() for c in t)}
        words = {t for t in said if t in self._vocabulary} - codes - self._kinds - _IGNORED
        if not codes and len(words - self._brands) < 2:
            return []  # a brand or one loose word is not an identity
        if all(t.isdigit() or _ORDINAL.fullmatch(t) for t in codes) and not words - {"gen"}:
            return []  # numbers alone are prices, sizes and counts
        found = [
            n for n in self._names if words <= n.tokens and all(_has(n.tokens, c) for c in codes)
        ]
        asked = words | codes | self._brands | self._kinds
        # "iPhone 16" is the iPhone 16, not also the 16 Pro: a name fully said wins.
        full = [n for n in found if all(t in asked or not t.isascii() for t in n.tokens)]
        return [n.product for n in full or found]

    def nearest(self, text: str) -> list[Product]:
        """The products of the line an unsold model belongs to ("s23": the S24, S25...), the
        most like what was said first, then the closest number."""
        found: dict[str, tuple[int, int, Product]] = {}
        said = set(self._said(text))
        for line, number in self._unsold(text):
            for name in self._names:
                numbers = [n for known, n in name.models if known == line]
                away = min((abs(n - number) for n in numbers), default=_NEAR + 1)
                if away <= _NEAR:  # a Galaxy Tab S11 is not the line of an S23
                    # Words beyond those said count against it: the plain model first.
                    extra = len({t for t in name.tokens if t.isascii()} ^ said)
                    found[name.product.id] = (extra, away, name.product)
        return [p for _, _, p in sorted(found.values(), key=lambda f: f[:2])]

    def unsold(self, text: str) -> list[str]:
        """Models said of a line the shop has in other numbers only ("s23" where it sells the
        S24 to S26, "iphone 12"). A code of no known line is not judged: it may be a spec."""
        return [
            f"{line}{number}" if len(line) <= _CODE_LETTERS else f"{line} {number}"
            for line, number in self._unsold(text)
        ]

    def _unsold(self, text: str) -> list[tuple[str, int]]:
        sold = {m for n in self._names for m in n.models}
        lines = {line for line, _ in sold} - self._kinds - self._brands
        return [
            (line, number)
            for line, number in _models(self._said(text))
            if line in lines and (line, number) not in sold and 2 < number < 100
        ]

    def _said(self, text: str) -> list[str]:
        """The text's tokens as names have them, without sizes, split codes joined."""
        said: list[str] = []
        for token in map(self._as_named, self._tokens(text)):
            if token.isdigit() and said and self._loose(said[-1]):
                said[-1] += token  # "xm 6"
            elif not _SIZE.fullmatch(token):
                said.append(token)
        return said

    def _as_named(self, token: str) -> str:
        """A long word one letter away from exactly one word of the names is that word, misheard
        or misspelled ("نكتيرن": "نوكتيرن"). Codes and numbers are never corrected."""
        if token in self._vocabulary or token in self._kinds or len(token) < 6:
            return token
        if any(c.isdigit() for c in token):
            return token
        near = [t for t in self._long_words if one_edit(token, t)]
        return near[0] if len(near) == 1 else token

    def _loose(self, token: str) -> bool:
        """A short Latin piece no name has as a word: half of a model code."""
        return bool(re.fullmatch("[a-z]{2,3}", token)) and token not in self._vocabulary

    def tokens(self, text: str) -> list[str]:
        return self._said(text)

    def _tokens(self, text: str) -> list[str]:
        """The text's tokens in the spelling product names use."""
        raw = _TOKEN.findall(normalize(text))
        out: list[str] = []
        letters = ""
        for i, token in enumerate(raw):
            token = self.spellings.get(token, token)
            after = raw[i + 1].removeprefix("و") if i + 1 < len(raw) else ""
            if token in _NUMBERS and after in _TENS:  # "ستة وعشرين"
                raw[i + 1] = str(_NUMBERS[token] + _TENS[after])
                continue
            if token in _NUMBERS and after == "عشر":  # "ستة عشر"
                raw[i + 1] = str(_NUMBERS[token] + 10)
                continue
            if token in _TENS and raw[i + 1 : i + 2] and after in _NUMBERS:  # "twenty six"
                raw[i + 1] = str(_TENS[token] + _NUMBERS[after])
                continue
            token = str(_NUMBERS.get(token, token))
            letter = _LETTERS.get(token) or (token if re.fullmatch("[a-z]", token) else "")
            if letter:
                letters += letter
                continue
            if letters:
                if token.isdigit():  # "s 26"
                    out.append(letters + token)
                    letters = ""
                    continue
                out += self.spellings.get(letters, letters).split()
                letters = ""
            out += [UNITS.get(w) or _WORDS.get(w, w) for w in token.split()]
        out += self.spellings.get(letters, letters).split() if letters else []
        for i, token in enumerate(out[1:], 1):  # "Gen 2" and "2nd Gen" are one generation
            if out[i - 1] == "gen" and token.isdigit() and len(token) < 3:
                out[i] = token + {"1": "st", "2": "nd", "3": "rd"}.get(token, "th")
        return out


def _models(tokens: list[str]) -> list[tuple[str, int]]:
    """The lines and numbers a name states: "iphone 16", "s26", and the "xm6" of a longer code."""
    found = []
    for i, token in enumerate(tokens):
        if code := re.fullmatch(rf"(?:.*[\d-])?([a-z]{{1,{_CODE_LETTERS}}})(\d+)\+?", token):
            found.append((code[1], int(code[2])))
        elif token.isdigit() and i and re.fullmatch("[a-z]{4,}", tokens[i - 1]):
            found.append((tokens[i - 1], int(token)))
    return found


def _has(name: frozenset[str], code: str) -> bool:
    """A name holds a model code said whole or, of a longer code, its distinctive end or start
    ("xm6" of "wh-1000xm6"). A plain number must be a word of the name itself."""
    if code in name:
        return True
    if code.isdigit() or len(code) < 3:
        return False
    plain = code.replace("-", "")
    return any(
        t.endswith(plain) or (len(plain) >= 5 and t.startswith(plain))
        for t in (w.replace("-", "") for w in name)
    )


def one_edit(a: str, b: str) -> bool:
    """The words differ by one letter added, dropped or changed, or two neighbours swapped."""
    if len(a) == len(b):
        mismatches = [i for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]
        return len(mismatches) == 1 or (
            len(mismatches) == 2
            and mismatches[1] == mismatches[0] + 1
            and a[mismatches[0]] == b[mismatches[1]]
            and a[mismatches[1]] == b[mismatches[0]]
        )
    if len(b) < len(a):
        a, b = b, a
    if len(b) != len(a) + 1:
        return False
    at = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), len(a))
    return a[at:] == b[at + 1 :]
