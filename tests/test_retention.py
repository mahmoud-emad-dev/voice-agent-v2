"""The retention prune deletes old turn records, and only those."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from vagent.observability import retention
from vagent.observability.measurement import UIAckRecord, append_record
from vagent.observability.retention import prune_ledger

NOW = datetime(2026, 12, 8, 12, tzinfo=UTC)


def line(days_ago: float, turn_id: str) -> str:
    at = (NOW - timedelta(days=days_ago)).isoformat()
    return json.dumps({"kind": "turn", "at": at, "turn_id": turn_id}) + "\n"


def test_records_past_the_period_are_deleted_and_the_rest_kept_in_order(tmp_path: Path) -> None:
    ledger = tmp_path / "turns.jsonl"
    ledger.write_text(
        line(45, "old")
        + line(30.5, "just-past")
        + "not json\n"
        + line(29.9, "inside")
        + line(0, "today"),
        encoding="utf-8",
    )
    result = prune_ledger(ledger, keep_days=30, now=NOW)
    assert (result.removed, result.kept) == (2, 3)
    kept = ledger.read_text(encoding="utf-8").splitlines()
    assert kept[0] == "not json"  # undatable lines are kept, never guessed
    assert [json.loads(k)["turn_id"] for k in kept[1:]] == ["inside", "today"]


def test_appends_after_a_prune_go_to_the_same_file(tmp_path: Path) -> None:
    ledger = tmp_path / "turns.jsonl"
    ledger.write_text(line(40, "old"), encoding="utf-8")
    assert prune_ledger(ledger, keep_days=30, now=NOW).removed == 1
    append_record(ledger, UIAckRecord(at=NOW, turn_id="t1", session_id="s1", site_id="x", acks=[]))
    assert [json.loads(k)["turn_id"] for k in ledger.read_text().splitlines()] == ["t1"]


def test_a_missing_ledger_is_nothing_to_do(tmp_path: Path) -> None:
    assert prune_ledger(tmp_path / "none.jsonl", keep_days=30).removed == 0


def test_the_command_uses_the_configured_ledger_and_period(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = tmp_path / "turns.jsonl"
    recent = datetime.now(UTC) - timedelta(days=2)
    ledger.write_text(
        json.dumps({"at": recent.isoformat()}) + "\n" + line(400, "old"), encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)  # no .env from the working copy
    monkeypatch.setenv("VAGENT_OBSERVABILITY__TURN_LEDGER_PATH", str(ledger))
    monkeypatch.setenv("VAGENT_OBSERVABILITY__RETENTION_DAYS", "7")
    retention.main()
    assert len(ledger.read_text().splitlines()) == 1
    log = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert (log["event"], log["removed"], log["kept"], log["keep_days"]) == (
        "ledger pruned",
        1,
        1,
        7,
    )
