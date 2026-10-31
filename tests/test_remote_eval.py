"""The remote tool-case runner, against the app in process with a scripted model."""

from pathlib import Path
from typing import Any

import yaml
from fastapi.testclient import TestClient

from evals.tools.remote import run_case, runnable
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.ports import ToolCall
from vagent.config import Settings
from vagent.main import create_app

CASE: dict[str, Any] = {
    "vars": {
        "case_id": "x-1",
        "message": "phones under 2000",
        "expect": {"tools": ["search_products"], "args": {"search_products": {"max_price": 2000}}},
    }
}


def test_a_case_is_scored_on_what_the_public_api_shows(tmp_path: Path) -> None:
    search = ToolCall("c1", "search_products", {"category": "phones", "max_price": 3000})
    settings = Settings(
        _env_file=None,
        observability={"turn_ledger_path": tmp_path / "t.jsonl"},
        model={"tools": True},
    )
    with TestClient(create_app(settings, FakeTextModel(scripts=[[[search], "Here."]]))) as client:
        row = run_case(client, CASE, {})
    # The wrong max_price is invisible from outside: the argument layer is not scored here.
    assert row["status"] == 200 and row["pass"] and row["tools"] == ["search_products"]


def test_cases_that_need_a_seeded_history_are_not_run() -> None:
    cases = yaml.safe_load(Path("evals/tools/tool_v0.yaml").read_text(encoding="utf-8"))
    assert runnable(CASE) and not all(runnable(c) for c in cases)
