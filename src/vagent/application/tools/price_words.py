"""Prices and order numbers in words, beside the number in every tool result.

The model turned the digits it read into other words now and then: 4598 was asked about as
"four thousand two hundred ninety-eight", 499 as 490. Given the words, it only reads them.
"""

from typing import Any, Literal

# The money fields of the tool results. "total" is money only beside a currency: in a search
# it counts products.
_MONEY = frozenset({"price", "price_max", "unit_price", "line_total", "subtotal"})

_EN_ONES = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_EN_TENS = ["_", "_", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_AR_ONES = [
    "صفر",
    "واحد",
    "اثنين",
    "ثلاثة",
    "أربعة",
    "خمسة",
    "ستة",
    "سبعة",
    "ثمانية",
    "تسعة",
    "عشرة",
    "احدعش",
    "اثنعش",
    "ثلاثطعش",
    "أربعطعش",
    "خمسطعش",
    "ستطعش",
    "سبعطعش",
    "ثمنطعش",
    "تسعطعش",
]
_AR_TENS = ["_", "_", "عشرين", "ثلاثين", "أربعين", "خمسين", "ستين", "سبعين", "ثمانين", "تسعين"]
_AR_HUNDREDS = [
    "_",
    "مية",
    "ميتين",
    "ثلاثمية",
    "أربعمية",
    "خمسمية",
    "ستمية",
    "سبعمية",
    "ثمانمية",
    "تسعمية",
]


def with_price_words(content: Any, lang: Literal["ar", "en"]) -> Any:
    """A tool result (plain JSON values) with `<field>_in_words` after each money field."""
    if isinstance(content, list):
        return [with_price_words(item, lang) for item in content]
    if not isinstance(content, dict):
        return content
    out: dict[str, Any] = {}
    for key, value in content.items():
        out[key] = with_price_words(value, lang)
        money = key in _MONEY or (key == "total" and "currency" in content)
        if money and isinstance(value, int | float):
            out[f"{key}_in_words"] = price_words(value, lang)
        if key == "order_id" and isinstance(value, str) and value.isdigit():
            out["order_id_in_words"] = price_words(int(value), lang)  # 1870 was said as 4870
    return out


def price_words(amount: float, lang: Literal["ar", "en"]) -> str:
    whole, cents = divmod(round(amount * 100), 100)
    if whole >= 1_000_000:  # no shop here sells at these prices: the number itself
        return f"{amount:g}"
    say = _arabic if lang == "ar" else _english
    if not cents:
        return say(whole)
    if lang == "en":
        return f"{say(whole)} point {' '.join(_EN_ONES[int(d)] for d in f'{cents:02d}')}"
    return f"{say(whole)} فاصلة {'صفر ' if cents < 10 else ''}{say(cents)}"


def _english(n: int) -> str:
    if n < 20:
        return _EN_ONES[n]
    if n < 100:
        return _EN_TENS[n // 10] + (f"-{_EN_ONES[n % 10]}" if n % 10 else "")
    size, name = (1000, "thousand") if n >= 1000 else (100, "hundred")
    rest = f" {_english(n % size)}" if n % size else ""
    return f"{_english(n // size)} {name}{rest}"


def _arabic(n: int) -> str:
    """As it is said in the Gulf and Egypt, not written Arabic: "ألف وسبعمية وتسعة وتسعين"."""
    if n < 20:
        return _AR_ONES[n]
    if n < 100:
        ones = f"{_AR_ONES[n % 10]} و" if n % 10 else ""
        return ones + _AR_TENS[n // 10]
    if n < 1000:
        head, rest = _AR_HUNDREDS[n // 100], n % 100
    else:
        thousands, rest = divmod(n, 1000)
        if thousands <= 2:
            head = ("ألف", "ألفين")[thousands - 1]
        elif thousands <= 10:
            head = f"{_AR_ONES[thousands]} آلاف"
        else:
            head = f"{_arabic(thousands)} ألف"
    return f"{head} و{_arabic(rest)}" if rest else head
