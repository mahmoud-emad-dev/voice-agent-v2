"""Deletes turn-ledger lines older than the retention period (`vagent-prune`).

The turn ledger holds visitor-derived content (tool arguments, search queries), so a
deployment keeps it for a stated time only; a daily timer runs this command
(deploy/vagent-prune.timer). Resource snapshots hold no visitor data and are kept.

The file is rewritten in place under an exclusive lock that `append_record` also takes:
the running service waits for the rewrite (milliseconds at demo volume) and then appends
to the same file, so no record written meanwhile is lost.
"""

import fcntl
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import structlog

from vagent.config import Settings
from vagent.observability.logging import configure_logging

logger = structlog.stdlib.get_logger("vagent.retention")


@dataclass(frozen=True)
class Pruned:
    removed: int
    kept: int


def prune_ledger(path: Path, *, keep_days: int, now: datetime | None = None) -> Pruned:
    """Remove the records whose `at` is more than `keep_days` before `now`.

    A line without a readable `at` is kept: the command deletes only what it can date.
    """
    cutoff = (now or datetime.now(UTC)) - timedelta(days=keep_days)
    if not path.exists():
        return Pruned(removed=0, kept=0)
    with path.open("r+", encoding="utf-8") as ledger:
        fcntl.flock(ledger, fcntl.LOCK_EX)
        lines = ledger.readlines()
        kept = [line for line in lines if not _older(line, cutoff)]
        if len(kept) < len(lines):
            ledger.seek(0)
            ledger.writelines(kept)
            ledger.truncate()
    return Pruned(removed=len(lines) - len(kept), kept=len(kept))


def _older(line: str, cutoff: datetime) -> bool:
    try:
        at = datetime.fromisoformat(json.loads(line)["at"])
    except ValueError, KeyError, TypeError:
        return False
    return at < cutoff


def main() -> None:
    settings = Settings()
    configure_logging(settings)
    obs = settings.observability
    result = prune_ledger(obs.turn_ledger_path, keep_days=obs.retention_days)
    logger.info(
        "ledger pruned",
        ledger="turns",
        keep_days=obs.retention_days,
        removed=result.removed,
        kept=result.kept,
    )


if __name__ == "__main__":
    main()
