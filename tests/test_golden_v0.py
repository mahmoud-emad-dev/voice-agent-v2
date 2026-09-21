from pathlib import Path
from typing import Any

import pytest
import yaml

from evals.text.checks import check_reply

GOLDEN = Path(__file__).parents[1] / "evals" / "text" / "golden_v0.yaml"
KNOWN_CHECKS = {
    "language",
    "max_chars",
    "max_questions",
    "must_include_any",
    "must_not_match",
    "not_repeat_last",
}


def load_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = yaml.safe_load(GOLDEN.read_text(encoding="utf-8"))
    return cases


def test_golden_cases_are_complete_and_unreviewed_until_a_human_says_so() -> None:
    cases = load_cases()
    ids = [case["vars"]["case_id"] for case in cases]

    assert len(ids) == len(set(ids)) >= 30
    for case in cases:
        case_vars, meta = case["vars"], case["metadata"]
        assert case["description"] and case_vars["message"], case_vars["case_id"]
        assert case_vars["expected_behaviour"] and case_vars["must_not"], case_vars["case_id"]
        assert {"category", "language", "dialect", "turns"} <= meta.keys(), case_vars["case_id"]
        # A typo in a check name would silently skip that check.
        assert set(case_vars["checks"]) <= KNOWN_CHECKS, case_vars["case_id"]
        assert all(m["role"] in {"user", "assistant"} for m in case_vars["history"])
        assert meta["review"] in {"draft", "reviewed"}


LAST_REPLY = "عندنا Sea Musk بـ 480 جنيه و Citrus Breeze بـ 650 جنيه."


def case_vars(**overrides: Any) -> dict[str, Any]:
    history = [
        {"role": "user", "content": "عايز برفان رجالي للصيف"},
        {"role": "assistant", "content": LAST_REPLY},
    ]
    return {"history": history, "message": "والتاني سعره كام؟", "checks": {}} | overrides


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
    ],
)
def test_deterministic_checks(reply: str, checks: dict[str, Any], passes: bool) -> None:
    result = check_reply(reply, case_vars(checks=checks))

    assert result["pass"] is passes, result["reason"]
