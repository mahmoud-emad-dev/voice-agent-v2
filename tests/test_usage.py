"""The usage report adds each cost once, and to the right site, lane and tier."""

import json
from pathlib import Path
from typing import Any

import pytest

from vagent.usage import read, summarize

AT = "2026-12-05T10:00:00+00:00"


def turn(turn_id: str, usd: float | None, **over: Any) -> dict[str, Any]:
    return {
        "kind": "turn", "at": AT, "turn_id": turn_id, "site_id": "a", "session_id": "s1",
        "route": "groq", "model_id": "m", "model_tier": "cheap", "outcome": "ok",
        "input_tokens": 100, "output_tokens": 10, "cost_usd": usd,
    } | over  # fmt: skip


def voice(kind: str, **over: Any) -> dict[str, Any]:
    return {"kind": kind, "at": AT, "site_id": "a", "session_id": "v1", "model_id": "live"} | over


RECORDS = [
    turn("t1", 0.01, summary={"cost_usd": 0.002}),
    turn("t2", None, outcome="error"),  # the first model failed,
    turn("t2", 0.02, model_tier="strong", fallback_from="timeout"),  # the backup answered
    turn("t3", 0.04, session_id="v1", delegation_id="d1"),
    {"kind": "delegation", "at": AT, "site_id": "a", "session_id": "v1", "cost_usd": 0.04},
    voice("voice_turn", turn_id="t4", stored=True, cost_usd=0.4),
    voice("voice_session", seconds=90.0, input_tokens=900, output_tokens=90, cost_usd=0.5),
    turn("t5", 0.08, site_id="b"),
    {"kind": "cascade_turn", "at": AT, "turn_id": "t5", "site_id": "b", "session_id": "s1"},
]


def test_a_site_pays_for_each_model_run_once() -> None:
    table = summarize(RECORDS)
    assert table["a"].usd == pytest.approx(0.01 + 0.002 + 0.02 + 0.04 + 0.5)
    assert (table["a"].answered, table["a"].failed, table["a"].unpriced) == (3, 1, 1)
    assert table["b"].usd == pytest.approx(0.08)


def test_lanes_tiers_and_sessions_are_told_apart() -> None:
    lanes = {lane: round(use.usd, 3) for lane, use in summarize(RECORDS, "lane").items()}
    assert lanes == {
        "text": 0.032, "delegated work": 0.04, "native voice": 0.5,
        "cascade (speech not priced)": 0.08,
    }  # fmt: skip
    assert summarize(RECORDS, "tier")["strong"].usd == pytest.approx(0.02)
    assert summarize(RECORDS, "session")["a/v1"].usd == pytest.approx(0.54)


def test_a_broken_line_does_not_stop_the_report(tmp_path: Path) -> None:
    ledger = tmp_path / "turns.jsonl"
    ledger.write_text(f'{json.dumps(RECORDS[0])}\n{{"kind": "tu\n{json.dumps(RECORDS[7])}\n')
    assert len(list(read(ledger))) == 2
