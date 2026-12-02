"""Numbers a reply states, checked against the facts it may rest on.

Prices, stock counts, days and order numbers are where an invented fact does harm, and they
can be checked without a model: every number in the reply must appear in a tool result or in
what the visitor said. It is a floor, not a proof: a wrong word ("in stock") passes here.
"""

import json
import re
from collections.abc import Iterable
from typing import Any

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫", "01234567890123456789.")  # noqa: RUF001
# A number standing alone: the digits of a model name ("WH-1000XM5", "S23") are not one.
_STANDALONE = re.compile(r"(?<![\w.\-])\d+(?:[,٬]\d{3})*(?:\.\d+)?(?![\w\-]|\.\d)")
_ANY = re.compile(r"\d+(?:[,٬]\d{3})*(?:\.\d+)?")


_CURRENCY = (
    r"(?:SAR|EGP|AED|USD|riyals?|pounds?|dollars?|ريالا?ت?|ر\.س|جنيها?ت?|جنيه|درهم|دولار|[$€£])"
)
_AMOUNT = r"(\d+(?:[,٬]\d{3})*(?:\.\d+)?)"
_MONEY = re.compile(rf"{_AMOUNT}\s*{_CURRENCY}|{_CURRENCY}\s*{_AMOUNT}", re.IGNORECASE)
_NUMBER_WORD = (
    r"(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|forty"
    r"|fifty|sixty|seventy|eighty|ninety|hundred|thousand"
    r"|ثلاث\w*|اربع\w*|أربع\w*|خمس\w*|ست\w*|سبع\w*|ثمان\w*|تسع\w*|عشر\w*|مي[ةه]|مئ[ةه]|مائة|ألف|الف)"
)
_WORDED = re.compile(rf"\b(?:و)?{_NUMBER_WORD}\s+{_CURRENCY}", re.IGNORECASE)

# Small counts a visitor says as a word ("two days ago"); the reply may write the digit.
_COUNTS = {
    2: "two|اثنين|اتنين|يومين|اسبوعين|أسبوعين|شهرين",
    3: "three|ثلاثة?|تلاتة?",
    4: "four|[أا]ربعة?",
    5: "five|خمسة?",
    6: "six|ستة?",
    7: "seven|سبعة?",
    8: "eight|ثماني?ة?|تماني?ة?",
    9: "nine|تسعة?",
    10: "ten|عشرة?",
}


def _counts(text: str) -> set[float]:
    return {float(n) for n, words in _COUNTS.items() if re.search(rf"\b(?:{words})\b", text, re.I)}


def _plain(text: str) -> str:
    return text.translate(_DIGITS)


def _values(pattern: re.Pattern[str], text: str) -> set[float]:
    found = pattern.findall(_plain(text))
    return {float(re.sub(r"[,٬]", "", number)) for number in found}


def unsupported_numbers(reply: str, facts: Iterable[Any], said: Iterable[str]) -> list[float]:
    """The numbers in `reply` that neither the facts nor the visitor's words contain. 1 is
    skipped: "one of them" is written as a digit too often to mean anything.

    An amount of money must be in the facts: a price the visitor heard somewhere is not the
    shop's. (A budget they named is: the search result repeats the limits it applied.)"""
    given: set[float] = set()
    for fact in facts:
        given |= _values(_ANY, json.dumps(fact, ensure_ascii=False))
    heard = {1.0}
    for words in said:
        heard |= _values(_ANY, words) | _counts(words)
    money = {
        float(re.sub(r"[,٬]", "", next(filter(None, m)))) for m in _MONEY.findall(_plain(reply))
    }
    return sorted((_values(_STANDALONE, reply) - given - heard) | (money - given))


def amount_in_words(reply: str) -> bool:
    """Whether the reply spells an amount of money ("ninety-nine riyals"): it cannot be
    checked, so a worker, told to write digits, is not trusted with it."""
    return _WORDED.search(_plain(reply)) is not None
