from pathlib import Path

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
