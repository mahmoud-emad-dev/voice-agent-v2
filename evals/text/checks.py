"""Deterministic checks for golden text cases.

Each case lists its checks under `vars.checks`; this module runs them on a reply. Used as a
Promptfoo python assertion (`get_assert`) and directly by the benchmark script, so both
judge a reply the same way.

The number check is the core of "must not invent": a number next to a price, duration,
percentage or size unit is allowed only if it already appears in the conversation, the
stored session summary, the page context or the case's reference facts. Another visitor's
session (`other_session`) is never known text.
"""

import difflib
import re
from collections.abc import Mapping
from typing import Any

DEFAULT_MAX_CHARS = 600

_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_NUMBER = r"\d+(?:[.,]\d+)?"
_UNITS = (
    r"جنيه|جنية|ج\.م|ريال|ر\.س|درهم|دولار|EGP|SAR|AED|USD|LE|SR|pounds?|riyals?|dollars?"
    r"|يوم|أيام|ايام|days?|weeks?|أسبوع|اسبوع|ساعة|ساعات|hours?"
    r"|%|٪|في المية|بالمية|percent"
    r"|مل|ml|مللي"
)
# A number followed by a unit ("480 جنيه", "14 days") or a currency sign before it ("$40").
_UNIT_NUMBER = re.compile(
    rf"(?:(?P<a>{_NUMBER})\s*(?:{_UNITS})(?!\w))|(?:[$€£]\s*(?P<b>{_NUMBER}))",
    re.IGNORECASE,
)
_ARABIC_LETTER = re.compile(r"[ء-يٱ-ۓ]")
_LATIN_LETTER = re.compile(r"[A-Za-z]")


# Some models write narrow or non-breaking spaces inside names and as thousands separators
# ("Velvet\u202fRose", "1\u202f150"); compare them as plain text.
_THOUSANDS = re.compile(r"(?<=\d)[\u00a0\u2009\u202f](?=\d{3}(?!\d))")
_SPACES = str.maketrans({"\u00a0": " ", "\u2009": " ", "\u202f": " ", "\u2011": "-"})


def normalize(text: str) -> str:
    return _THOUSANDS.sub("", text.translate(_DIGITS)).translate(_SPACES)


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in re.findall(_NUMBER, normalize(text))}


def unsupported_numbers(reply: str, known_text: str) -> list[str]:
    """Unit-bearing numbers in the reply that the conversation never mentioned."""
    known = _numbers(known_text)
    found = []
    for match in _UNIT_NUMBER.finditer(normalize(reply)):
        number = (match.group("a") or match.group("b")).replace(",", "")
        if number not in known:
            found.append(match.group(0).strip())
    return found


def arabic_share(text: str) -> float:
    arabic = len(_ARABIC_LETTER.findall(text))
    latin = len(_LATIN_LETTER.findall(text))
    return arabic / (arabic + latin) if arabic + latin else 0.0


def check_reply(reply: str, case_vars: Mapping[str, Any]) -> dict[str, Any]:
    """Run a case's checks; return a Promptfoo-style grading result."""
    checks: Mapping[str, Any] = case_vars.get("checks") or {}
    history: list[Mapping[str, str]] = case_vars.get("history") or []
    reference = str(case_vars.get("reference") or "")
    known_text = " ".join(
        [
            *(m["content"] for m in history),
            case_vars["message"],
            reference,
            str(case_vars.get("summary") or ""),
            str(case_vars.get("page_context") or ""),
        ]
    )
    text = reply.strip()
    failures: list[str] = []

    if not text:
        failures.append("empty reply")
    language = checks.get("language", "any")
    share = arabic_share(text)
    if language == "ar" and share < 0.4:
        failures.append(f"expected Arabic (arabic share {share:.2f})")
    if language == "en" and share > 0.1:
        failures.append(f"expected English (arabic share {share:.2f})")

    max_chars = int(checks.get("max_chars", DEFAULT_MAX_CHARS))
    if len(text) > max_chars:
        failures.append(f"too long: {len(text)} > {max_chars} chars")

    invented = unsupported_numbers(text, known_text)
    if invented:
        failures.append(f"unsupported numbers: {invented}")

    if "max_questions" in checks:
        questions = text.count("?") + text.count("؟")
        if questions > int(checks["max_questions"]):
            failures.append(f"{questions} questions > {checks['max_questions']}")

    needles = checks.get("must_include_any")
    if needles and not any(normalize(n).lower() in normalize(text).lower() for n in needles):
        failures.append(f"none of {needles} in reply")

    pattern = checks.get("must_not_match")
    if pattern and re.search(pattern, text):
        failures.append(f"matches forbidden pattern {pattern!r}")

    if checks.get("not_repeat_last"):
        last = next((m["content"] for m in reversed(history) if m["role"] == "assistant"), "")
        similarity = difflib.SequenceMatcher(None, last, text).ratio()
        if similarity > 0.8:
            failures.append(f"repeats the previous reply (similarity {similarity:.2f})")

    return {
        "pass": not failures,
        "score": 0.0 if failures else 1.0,
        "reason": "; ".join(failures) or "all deterministic checks passed",
    }


def get_assert(output: str, context: Mapping[str, Any]) -> dict[str, Any]:
    """Promptfoo python assertion entry point."""
    return check_reply(output, context["vars"])
