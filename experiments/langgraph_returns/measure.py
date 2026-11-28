"""The storage and time one happy-path return costs on each engine (start, confirm, done).

    uv run --group experiments pytest -q -s experiments/langgraph_returns/measure.py

Prints the numbers, and writes them to $RETURNS_COST_JSON when set. It asserts only that
every run completed; run it on an otherwise idle machine.
"""

import json
import os
import statistics
import time
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, event, text

from experiments.langgraph_returns.test_langgraph_returns import checkpoint_tables, langgraph
from tests.conftest import Postgres
from tests.returns_world import REQUEST, SCENARIOS, EngineFactory, plain, visitor, world
from vagent.domain.workflows import UserEvent

__all__ = ["checkpoint_tables"]
pytestmark = pytest.mark.anyio
RUNS = 20
ENGINES: dict[str, tuple[EngineFactory, tuple[str, ...]]] = {
    "plain": (plain, ("workflows",)),
    "langgraph": (langgraph, ("checkpoints", "checkpoint_writes", "checkpoint_blobs")),
}
RESULTS: dict[str, dict[str, float]] = {}


@pytest.mark.parametrize("engine", list(ENGINES))
async def test_cost(postgres: Postgres, checkpoint_tables: None, engine: str) -> None:
    factory, tables = ENGINES[engine]
    start_ms, confirm_ms, writes = [], [], 0
    async with world(postgres, factory, SCENARIOS[0]) as run:
        assert run.db is not None and run.engine is not None

        def count(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
            nonlocal writes
            writes += statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))

        for i in range(RUNS):
            run.shop._returns.clear()
            me = await visitor(run)
            event.listen(run.db.sync_engine, "before_cursor_execute", count)
            began = time.perf_counter()
            state = await run.engine.start(me, "s", REQUEST)
            proposed = time.perf_counter()
            click = UserEvent(type="confirm", key=f"k{i}")
            done = await run.engine.resume(me, state.workflow_id, click)
            ended = time.perf_counter()
            event.remove(run.db.sync_engine, "before_cursor_execute", count)
            assert done.status == "completed"
            start_ms.append((proposed - began) * 1000)
            confirm_ms.append((ended - proposed) * 1000)

    owner = create_engine(postgres.owner_url)
    with owner.connect() as db:
        rows = size = 0
        for table in tables:
            found = db.execute(text(f"SELECT count(*), sum(pg_column_size(t.*)) FROM {table} t"))
            each, bytes_ = found.one()
            rows, size = rows + each, size + (bytes_ or 0)
    owner.dispose()
    RESULTS[engine] = {
        "runs": RUNS,
        # On the application's pool only: LangGraph's checkpointer writes on its own.
        "app_pool_writes_per_workflow": writes / RUNS,
        "rows_per_workflow": rows / RUNS,
        "bytes_per_workflow": round(size / RUNS),
        "start_ms_p50": round(statistics.median(start_ms), 1),
        "confirm_ms_p50": round(statistics.median(confirm_ms), 1),
        "confirm_ms_p95": round(statistics.quantiles(confirm_ms, n=20)[-1], 1),
    }
    print(engine, RESULTS[engine])
    if out := os.environ.get("RETURNS_COST_JSON"):
        Path(out).write_text(json.dumps(RESULTS, indent=2), encoding="utf-8")  # noqa: ASYNC240
