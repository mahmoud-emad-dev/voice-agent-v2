import json
from pathlib import Path

from scripts.resource_snapshot import main
from vagent.observability.measurement import ResourceSnapshot


def test_snapshot_measures_a_real_server_and_appends_to_the_ledger(tmp_path: Path) -> None:
    ledger = tmp_path / "bench" / "resources.jsonl"
    ledger.parent.mkdir()
    ledger.write_text('{"earlier": "record"}\n')

    assert main(["--idle-seconds", "0.2", "--ledger", str(ledger)]) == 0

    earlier, line = ledger.read_text().splitlines()
    assert json.loads(earlier) == {"earlier": "record"}  # append-only
    record = ResourceSnapshot.model_validate_json(line)
    assert record.startup_to_ready_ms > 0
    assert record.idle_rss_mb > 0
    assert record.clean_shutdown
    assert len(record.git_sha) == 40
