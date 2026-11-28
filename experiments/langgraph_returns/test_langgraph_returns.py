"""The LangGraph engine through the same returns_v0 scenarios as the service's own engine.

    uv run --group experiments pytest -q experiments/langgraph_returns

Not part of the service's test run: LangGraph is not one of its dependencies.
"""

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Postgres
from tests.returns_world import (
    REQUEST,
    SCENARIOS,
    SITE,
    WINDOW,
    Engine,
    Shop,
    play,
    visitor,
    world,
)
from vagent.application.returns import ReturnsDesk
from vagent.domain.workflows import UserEvent

pytest.importorskip("langgraph")
from experiments.langgraph_returns.engine import LangGraphReturnWorkflows, open_saver

pytestmark = pytest.mark.anyio


def conninfo(postgres: Postgres, owner: bool = False) -> str:
    url = postgres.owner_url if owner else postgres.app_url
    return postgres.sync_url(url.set(drivername="postgresql"))


async def langgraph(
    postgres: Postgres, db: AsyncEngine, shop: Shop, clock: Callable[[], datetime]
) -> Engine:
    saver = await open_saver(conninfo(postgres))
    engine = LangGraphReturnWorkflows(saver, db, {SITE: ReturnsDesk(shop, WINDOW)}, clock=clock)
    return engine, saver.conn.close


@pytest.fixture(scope="session")
def checkpoint_tables(migrated_postgres: Postgres) -> None:
    """LangGraph's tables, created as the schema owner would (the operator's step)."""

    async def setup() -> None:
        saver = await open_saver(conninfo(migrated_postgres, owner=True))
        try:
            await saver.setup()
        finally:
            await saver.conn.close()

    asyncio.run(setup())


@pytest.mark.parametrize("case", SCENARIOS, ids=[c["id"] for c in SCENARIOS])
async def test_returns_v0(
    postgres: Postgres, checkpoint_tables: None, case: dict[str, Any]
) -> None:
    await play(postgres, langgraph, case)


async def test_it_never_traces_even_when_the_environment_asks(
    postgres: Postgres, checkpoint_tables: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A LangSmith tracer would send each step's state, the order proof included, off the
    # server: a variable set for another tool must not turn that on here.
    from langchain_core.tracers.langchain import LangChainTracer
    from langsmith.utils import get_env_var

    built: list[object] = []

    def refuse(*_: Any, **__: Any) -> None:
        built.append(object())  # langchain-core logs and swallows an exception raised here
        raise RuntimeError("no tracer")

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "not-a-key")
    monkeypatch.setattr(LangChainTracer, "__init__", refuse)
    get_env_var.cache_clear()  # langsmith reads the environment once
    async with world(postgres, langgraph, SCENARIOS[0]) as run:
        assert run.engine is not None
        me = await visitor(run)
        started = await run.engine.start(me, "s1", REQUEST)
        done = await run.engine.resume(me, started.workflow_id, UserEvent(type="confirm", key="k"))
        assert done.status == "completed"
    get_env_var.cache_clear()
    assert built == []
