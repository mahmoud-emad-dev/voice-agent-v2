from pathlib import Path
from typing import Any

import pytest

from evals.promptfoo_provider import call_api


@pytest.mark.anyio
async def test_provider_runs_a_golden_case_through_the_configured_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VAGENT_OBSERVABILITY__TURN_LEDGER_PATH", str(tmp_path / "t.jsonl"))
    history = [
        {"role": "user", "content": "Any musk perfumes?"},
        {"role": "assistant", "content": "White Musk and Musk Noir."},
    ]

    result = await call_api(
        "Tell me more about the last one.",
        {"config": {}},
        {"vars": {"message": "Tell me more about the last one.", "history": history}},
    )

    assert result["output"] == "[fake] Tell me more about the last one."
    assert result["metadata"]["recent_messages"] == 2 and result["metadata"]["route"] == "fake"
    assert result["tokenUsage"]["total"] > 0


@pytest.mark.anyio
async def test_provider_seeds_summary_other_session_and_page_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VAGENT_OBSERVABILITY__TURN_LEDGER_PATH", str(tmp_path / "t.jsonl"))
    message = "Is it within my budget?"
    case_vars: dict[str, Any] = {
        "site_id": "demo-electronics",
        "summary": "Budget 1500 SAR, wants a phone.",
        "other_session": [{"role": "user", "content": "budget 4899"}],
        "page_context": "Nabd X5, 1399 SAR",
        "message": message,
    }

    result = await call_api(message, {"config": {}}, {"vars": case_vars})

    assert result["metadata"]["summary_used"] is True
    assert result["metadata"]["recent_messages"] == 0
    # The fake model echoes the user message: the page arrives fenced as data in it.
    assert "<page_context>\nNabd X5, 1399 SAR\n</page_context>" in result["output"]
