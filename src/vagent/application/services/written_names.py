"""Product names as the shop writes them, in the text of a spoken reply.

A realtime voice model gives no written answer: the words on the screen are the transcript of
its audio. A name said in Arabic comes back spelled as it sounded ("الآيفون سبعة عشر", "بيكسل
تسعة إيه"), which a visitor cannot match to the page or search for. Here each such name is
written as the catalog has it ("iPhone 17", "Pixel 9a"). The audio is untouched, and a name
that is not certain is left as it was: a wrong model is worse than an odd spelling.
"""

import re
from collections.abc import Iterable

from vagent.application.retrieval.text import normalize
from vagent.application.services.names import _LETTERS, _NUMBERS, _TENS, _WORDS, ProductNames, _has
from vagent.domain.catalog import Product

# Vowel marks are part of a word: a transcript writes "سَفنتين" as readily as "سفنتين".
_LETTER = r"[^\W_][\u064b-\u065f\u0670\u0640]*"
_WORD = re.compile(rf"(?:{_LETTER})+(?:[-'’](?:{_LETTER})+)*")  # noqa: RUF001
_ARABIC = re.compile(r"[\u0600-\u06ff]")
# Scripts neither language uses (Greek is in Sony's camera names). The transcript of an
# Arabic number was once Russian.
_FOREIGN = re.compile(r"[\u0400-\u052f\u0900-\u1cff\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]+[ ]?")
_FOREIGN_END = re.compile(_FOREIGN.pattern.removesuffix("[ ]?") + "$")
# Small words written joined to a name, and what is kept of them before a Latin one.
_JOINED = {"وال": "و", "فال": "فـ", "بال": "بـ", "لل": "لـ", "ال": "", "و": "و", "ف": "فـ",
           "ب": "بـ", "ل": "لـ"}  # fmt: skip
_TEENS = {
    "احدعش": 11, "اطنعش": 12, "ثلطعش": 13, "اربعطعش": 14, "خمسطعش": 15, "ستعش": 16, "سطعش": 16,
    "سبعطعش": 17, "سبعتعش": 17, "ثمنطعش": 18, "تسعطعش": 19, "eleven": 11, "twelve": 12,
    "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "سفن": 7, "سيفن": 7, "ايت": 8, "ناين": 9, "تن": 10,
    "فايف": 5, "سكس": 6, "سكستين": 16, "سيفنتين": 17, "سفنتين": 17,
    "سيفينتين": 17, "فورتين": 14, "فيفتين": 15, "ايتين": 18, "ناينتين": 19,
}  # fmt: skip
_SUFFIXES = {
    "ايه": "a",
    "اي": "e",
    "a": "a",
    "e": "e",
}  # "Pixel 9a", "iPhone 17e": only right after a number
_LONGEST = 9  # words of a name as said


class WrittenNames:
    def __init__(self, names: ProductNames, products: Iterable[Product], lines: Iterable[str]):
        """`lines`: the shop's brands and product lines in every spelling ("بيكسل", "ماك بوك"):
        only they start a name."""
        self._names = names
        self._heads: dict[str, str] = {}
        for spelling in [*lines, *(p.brand for p in products)]:
            self._heads[normalize(spelling)] = "".join(normalize(spelling).split())

    def write(self, text: str) -> str:
        return self.write_open(text, done=True)[0]

    def write_open(self, text: str, *, done: bool = False) -> tuple[str, str]:
        """The part of a reply still arriving that can be shown, and the rest: a name that the
        next words may complete. `done`: nothing more comes."""
        if not done and (cut := _FOREIGN_END.search(text)):
            shown, still_open = self.write_open(text[: cut.start()])
            return shown, still_open + cut[0]
        text = _FOREIGN.sub("", text)
        words = list(_WORD.finditer(text))
        out, at, i = "", 0, 0
        while i < len(words):
            head = self._head(text, words, i)
            if head is None:
                i += 1
                continue
            kept, first, used = head
            end = i + used
            said = [first]
            while (
                end < len(words)
                and end - i < _LONGEST
                and not text[words[end - 1].end() : words[end].start()].strip()
                and self._goes_on(words[end][0])
            ):
                said.append(words[end][0])
                end += 1
            # Open while its last word, or the one after it, may still be growing.
            rest = text[words[end - 1].end() :]
            if not done and re.fullmatch(rf"\s*(?:{_LETTER})*", rest):
                return out + text[at : words[i].start()], text[words[i].start() :]
            spoken = _ARABIC.search(text[words[i].start() : words[end - 1].end()]) or any(
                normalize(w) in _TEENS or normalize(w) in _NUMBERS for w in said
            )
            found = self._written(said) if spoken else None
            if found is None:
                i += used
                continue
            name, count = found
            last = i + used + count - 2
            out += text[at : words[i].start()] + kept + name
            at, i = words[last].end(), last + 1
        if not done and words and self._may_start(text[words[-1].start() :]):
            last_word = max(at, words[-1].start())
            return out + text[at:last_word], text[last_word:]
        return out + text[at:], ""

    def _head(self, text: str, words: list[re.Match[str]], i: int) -> tuple[str, str, int] | None:
        """The brand or line that starts here: what was joined before it, its spelling, and
        how many words it takes."""
        for used in (2, 1):
            if i + used > len(words):
                continue
            word = normalize(text[words[i].start() : words[i + used - 1].end()])
            if word in self._heads:
                return "", self._heads[word], used
            for joined, kept in _JOINED.items():
                if word.startswith(joined) and word[len(joined) :] in self._heads:
                    return kept, self._heads[word[len(joined) :]], used
        return None

    def _may_start(self, end: str) -> bool:
        """The text's last word may still become a brand or line: "الآي" of "الآيفون", or
        "ماك " of "ماك بوك"."""
        word = normalize(end)
        cuts = [word, *(word[len(j) :] for j in _JOINED if word.startswith(j))]
        return any(h.startswith(c) for c in cuts for h in self._heads)

    def _goes_on(self, word: str) -> bool:
        word = normalize(word)
        return (
            word in _NUMBERS
            or word in _TEENS
            or word in _LETTERS
            or word in _WORDS
            or word in _SUFFIXES
            or word == "عشر"
            or word.removeprefix("و") in _TENS
            or word in self._heads
            or word in self._names.spellings
            or bool(re.fullmatch(r"[a-z]?\d+[a-z]?|[a-z]", word))
            or word in _WORDS.values()
        )

    def _written(self, said: list[str]) -> tuple[str, int] | None:
        """The catalog's writing of the longest start of these words that names one model, and
        how many of the words it covers."""
        for count in range(len(said), 1, -1):
            tokens: list[str] = []
            for word in map(normalize, said[:count]):
                if word in _SUFFIXES and tokens:
                    number = _digits(tokens)
                    if number:
                        tokens = [*tokens[: -number[1]], f"{number[0]}{_SUFFIXES[word]}"]
                        continue
                if word == "بلس" and tokens and tokens[-1] == "برو":
                    tokens[-1] = "pro+"
                elif word == "عشر" and not (tokens and tokens[-1] in _NUMBERS):
                    tokens.append("10")  # "إكس عشر"; after a number it is a teen
                else:
                    tokens.append(str(_TEENS.get(word, word)))
            asked = self._names.tokens(" ".join(tokens))
            codes = [t for t in asked if any(c.isdigit() for c in t)]
            found = [
                p
                for p in self._names.named(" ".join(tokens))
                if not _ARABIC.search(p.name.en + p.name.ar)  # written in Arabic: kept
            ]
            slices = {self._slice(p.name.en, asked, codes) for p in found} - {""}
            if len(slices) == 1 and (codes or self._all_said(next(iter(slices)), asked)):
                return slices.pop(), count
            # "سوني إكس إم ستة" fits two products of one code: its brand and that code.
            if found and len(codes) == 1 and not codes[0].isdigit() and len(asked) == 2:
                return f"{found[0].name.en.split()[0]} {codes[0].upper()}", count
        return None

    def _all_said(self, name: str, asked: list[str]) -> bool:
        """Without a model number the words must be the whole name: "آيفون برو" is not taken
        for the one iPhone Pro the shop has."""
        return set(self._names.tokens(name)) <= set(asked)

    def _slice(self, name: str, asked: list[str], codes: list[str]) -> str:
        """The catalog name from the first word that was said to the last one."""
        parts = name.split()
        hit = []
        for i, part in enumerate(parts):
            own = frozenset(self._names.tokens(part))
            if own & set(asked) or any(_has(own, c) for c in codes):
                hit.append(i)
        return " ".join(parts[hit[0] : hit[-1] + 1]).strip("(),") if hit else ""


def _digits(tokens: list[str]) -> tuple[int, int] | None:
    """The number the last words say and how many words it takes: "سبعه عشر" is 17, two."""
    last = tokens[-1]
    if last.isdigit():
        return int(last), 1
    if last == "عشر" and len(tokens) > 1 and tokens[-2] in _NUMBERS:
        return _NUMBERS[tokens[-2]] + 10, 2
    return (_NUMBERS[last], 1) if last in _NUMBERS else None
