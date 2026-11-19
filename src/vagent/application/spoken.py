"""The spoken form of a reply: what the cascade lane gives its text-to-speech.

The stored and displayed reply stays as the model wrote it ("SAR 425", "1,299 EGP",
"256GB"); only the copy sent to the TTS is rewritten, deterministically, for the things a
speech engine gets wrong when it reads text literally: currency codes and symbols (read
letter by letter, or before the number), thousands separators (read as pauses or as
"comma"), and unit abbreviations. Digits stay digits: the engines read numbers in the
reply's language, and number-to-words for Arabic depends on gender and case that a regex
cannot know. A phrase is never translated or paraphrased; brand and product names are
untouched.
"""

import re

# Currency names as said after the amount, by the reply's language.
_CURRENCIES = {
    "SAR": ("ريال", "riyals"),
    "EGP": ("جنيه", "pounds"),
    "AED": ("درهم", "dirhams"),
    "KWD": ("دينار", "dinars"),
    "QAR": ("ريال", "riyals"),
    "USD": ("دولار", "dollars"),
    "EUR": ("يورو", "euros"),
}
_ALIASES = {"$": "USD", "€": "EUR", "ر.س": "SAR", "ج.م": "EGP", "د.إ": "AED", "LE": "EGP"}
_UNITS = {
    "GB": ("جيجا", "gigabytes"),
    "TB": ("تيرا", "terabytes"),
    "MB": ("ميجا", "megabytes"),
    "mAh": ("مللي أمبير", "milliamp hours"),
    "Hz": ("هرتز", "hertz"),
    "W": ("وات", "watts"),
    "ml": ("مل", "millilitres"),
    "mm": ("مم", "millimetres"),
    "cm": ("سم", "centimetres"),
    "kg": ("كيلو", "kilograms"),
}

_NUMBER = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_CODE = "|".join(sorted((re.escape(c) for c in [*_CURRENCIES, *_ALIASES]), key=len, reverse=True))
# "SAR 425", "$425", "425 SAR", "425ر.س"; the code must stand alone (not inside a word).
_BEFORE = re.compile(rf"(?<![\w.])({_CODE})\s?({_NUMBER})")
_AFTER = re.compile(rf"({_NUMBER})\s?({_CODE})(?![\w])")
_UNIT = re.compile(rf"({_NUMBER})\s?({'|'.join(_UNITS)})(?![\w])")
_SEPARATED = re.compile(r"\d{1,3}(?:,\d{3})+")
_ARABIC = re.compile(r"[؀-ۿ]")


def spoken_form(text: str) -> str:
    arabic = bool(_ARABIC.search(text))
    pick = 0 if arabic else 1

    def money(amount: str, code: str) -> str:
        name = _CURRENCIES[_ALIASES.get(code, code)][pick]
        return f"{amount} {name}"

    text = _BEFORE.sub(lambda m: money(m[2], m[1]), text)
    text = _AFTER.sub(lambda m: money(m[1], m[2]), text)
    text = _UNIT.sub(lambda m: f"{m[1]} {_UNITS[m[2]][pick]}", text)
    return _SEPARATED.sub(lambda m: m[0].replace(",", ""), text)


# A sentence ends at . ! ? ؟ … or a line break followed by a space (a closing quote or
# bracket stays with it): "3.5" and "e.g.," do not end one.
_SENTENCE_END = re.compile(r"(?:[.!?؟…]+[\"'”)\]]*|\n)(?=\s)")


def complete_sentences(text: str) -> tuple[list[str], str]:
    """The finished sentences at the start of a reply still being written, and the rest."""
    done: list[str] = []
    start = 0
    for end in _SENTENCE_END.finditer(text):
        if sentence := text[start : end.end()].strip():
            done.append(sentence)
        start = end.end()
    return done, text[start:]


# The first chunk of a reply may end at a clause (، , ; :) rather than a sentence, once it is
# long enough to sound like a phrase: the visitor hears the agent seconds sooner, since a
# model writes its first sentence at about speaking pace. "1,299" is not a clause end.
_CLAUSE_END = re.compile(r"[،,;:](?=\s)")
MIN_FIRST_CHUNK_CHARS = 25


def first_chunk(text: str) -> tuple[str | None, str]:
    """The reply's first speakable chunk, if one is finished, and the rest."""
    done, _ = complete_sentences(text)
    if done:  # a whole first sentence: that is the chunk
        return done[0], text[text.index(done[0]) + len(done[0]) :]
    for end in _CLAUSE_END.finditer(text):
        if end.end() >= MIN_FIRST_CHUNK_CHARS:
            return text[: end.end()].strip(), text[end.end() :]
    return None, text
