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


def _values(pattern: re.Pattern[str], text: str) -> set[float]:
    found = pattern.findall(text.translate(_DIGITS))
    return {float(re.sub(r"[,٬]", "", number)) for number in found}


def unsupported_numbers(reply: str, facts: Iterable[Any], said: Iterable[str]) -> list[float]:
    """The numbers in `reply` that neither the facts nor the visitor's words contain. 1 is
    skipped: "one of them" is written as a digit too often to mean anything."""
    known = {1.0}
    for fact in facts:
        known |= _values(_ANY, json.dumps(fact, ensure_ascii=False))
    for words in said:
        known |= _values(_ANY, words)
    return sorted(_values(_STANDALONE, reply) - known)
