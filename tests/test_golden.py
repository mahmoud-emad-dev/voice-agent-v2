import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from evals.text.checks import check_reply
from vagent.bootstrap import load_sites

EVALS = Path(__file__).parents[1] / "evals" / "text"
KNOWN_CHECKS = {
    "language",
    "max_chars",
    "max_questions",
    "must_include_any",
    "must_not_match",
    "not_repeat_last",
}


def load_cases(name: str) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = yaml.safe_load((EVALS / name).read_text(encoding="utf-8"))
    return cases


def alternates_from_the_user(history: list[dict[str, str]]) -> bool:
    return all(m["role"] == ("user", "assistant")[i % 2] for i, m in enumerate(history))


@pytest.mark.parametrize("name", ["golden_v0.yaml", "golden_v1.yaml"])
def test_golden_cases_are_complete_and_unreviewed_until_a_human_says_so(name: str) -> None:
    cases = load_cases(name)
    ids = [case["vars"]["case_id"] for case in cases]
    sites = load_sites()

    assert len(ids) == len(set(ids)) >= 30
    for case in cases:
        case_vars, meta = case["vars"], case["metadata"]
        case_id = case_vars["case_id"]
        assert case["description"] and case_vars["message"], case_id
        assert case_vars["expected_behaviour"] and case_vars["must_not"], case_id
        assert {"category", "language", "dialect", "turns"} <= meta.keys(), case_id
        # A typo in a check name would silently skip that check.
        assert set(case_vars["checks"]) <= KNOWN_CHECKS, case_id
        if pattern := case_vars["checks"].get("must_not_match"):
            re.compile(pattern)
        assert case_vars.get("site_id", "demo-perfume") in sites, case_id
        # Seeded server sessions must look like real ones: the visitor speaks first.
        assert alternates_from_the_user(case_vars["history"]), case_id
        assert alternates_from_the_user(case_vars.get("other_session") or []), case_id
        assert meta["review"] in {"draft", "reviewed"}


LAST_REPLY = "عندنا Sea Musk بـ 480 جنيه و Citrus Breeze بـ 650 جنيه."


def case_vars(**overrides: Any) -> dict[str, Any]:
    history = [
        {"role": "user", "content": "عايز برفان رجالي للصيف"},
        {"role": "assistant", "content": LAST_REPLY},
    ]
    return {
        "history": history,
        "message": "والتاني سعره كام؟",
        "summary": "Budget 600 EGP.",
        "checks": {},
    } | overrides


@pytest.mark.parametrize(
    ("reply", "checks", "passes"),
    [
        ("Citrus Breeze سعره ٦٥٠ جنيه.", {"language": "ar"}, True),  # number from history
        ("Citrus Breeze سعره 700 جنيه.", {"language": "ar"}, False),  # invented price
        ("الشحن بياخد 3 أيام.", {}, False),  # invented duration
        ("It costs 650 pounds.", {"language": "ar"}, False),  # wrong language
        ("سعره 650 جنيه.", {"must_include_any": ["480"]}, False),
        (LAST_REPLY, {"not_repeat_last": True}, False),
        ("", {}, False),
        ("Citrus Breeze سعره ٦٠٠ جنيه.", {"language": "ar"}, True),  # number from the summary
        # Narrow no-break spaces inside names and numbers read as plain text.
        ("Sea\u202fMusk is\u202f480\u202fpounds.", {"must_include_any": ["Sea Musk"]}, True),
        ("It is about 1\u202f480 pounds.", {}, False),  # 1480 was never mentioned
    ],
)
def test_deterministic_checks(reply: str, checks: dict[str, Any], passes: bool) -> None:
    result = check_reply(reply, case_vars(checks=checks))

    assert result["pass"] is passes, result["reason"]
