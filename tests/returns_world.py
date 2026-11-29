"""The world every return-workflow engine is tested in: real PostgreSQL, a shop that can
fail in the ways a real one does, a clock the test moves, and the returns_v0 scenarios
(evals/workflows/returns_v0.yaml). Shared by the service's engine (test_returns_workflow)
and the measured alternative in experiments/.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import Postgres
from vagent.adapters.outbound.commerce.fixture import FixtureCommerce
from vagent.adapters.outbound.postgres.database import create_engine
from vagent.adapters.outbound.postgres.returns_workflow import PostgresReturnWorkflows
from vagent.adapters.outbound.postgres.sites import register_sites
from vagent.adapters.outbound.postgres.visitor_store import PostgresVisitorStore
from vagent.application.ports import WorkflowPort
from vagent.application.returns import ReturnsDesk
from vagent.bootstrap import load_catalogs, load_sites
from vagent.config import DatabaseSettings
from vagent.domain.commerce import (
    CommerceError,
    EffectOutcomeUnknown,
    OrderItem,
    OrderProof,
    OrderView,
    ReturnReason,
    ReturnReceipt,
)
from vagent.domain.sessions import Scope
from vagent.domain.workflows import ReturnRequest, UnknownWorkflow, UserEvent

SCENARIOS = yaml.safe_load(
    (Path(__file__).parents[1] / "evals" / "workflows" / "returns_v0.yaml").read_text("utf-8")
)
SITE = "demo-electronics"
CATALOG = load_catalogs(load_sites())[SITE].catalog
PROOF = OrderProof(order_id=1042, order_key="wc_order_Ab12Cd34Ef", email="sara@example.com")
ITEM = "Sony WH-1000XM5"
WINDOW = timedelta(days=14)


class Crash(BaseException):
    """The process dies here: nothing after this line runs, no handler sees it."""


class Shop(FixtureCommerce):
    """The fixture shop over a network that can fail: the process can die around the effect,
    the effect's answer can be lost, and the shop can stop answering."""

    def __init__(self, order: OrderView, refuse: bool) -> None:
        super().__init__(CATALOG, [(PROOF, order)])
        self.crash_at: str | None = None
        self.lose_answer: str | None = None  # "landed" or "dropped": the next effect's fate
        self.down = False
        self.before_order: Callable[[], Awaitable[None]] | None = None  # runs once
        self.refuse = refuse
        self.asked = 0  # effect requests that reached the shop

    async def order(self, proof: OrderProof) -> OrderView | None:
        hook, self.before_order = self.before_order, None
        if hook is not None:
            await hook()
        if self.down:
            raise CommerceError("unavailable", "timeout")
        return await super().order(proof)

    async def returns(self, proof: OrderProof) -> list[ReturnReceipt]:
        await asyncio.sleep(0.02)  # a network round trip
        return await super().returns(proof)

    async def request_return(
        self, proof: OrderProof, item: str, quantity: int, reason: ReturnReason, reference: str
    ) -> ReturnReceipt:
        point, self.crash_at = self.crash_at, None
        if point == "before_effect":
            raise Crash
        self.asked += 1
        # A network round trip: racing requests overlap here, as they would on a real shop.
        await asyncio.sleep(0.02)
        if self.refuse:
            raise CommerceError("rejected", "the shop refused")
        fate, self.lose_answer = self.lose_answer, None
        if fate == "dropped":
            raise EffectOutcomeUnknown("timeout")
        receipt = await super().request_return(proof, item, quantity, reason, reference)
        if fate == "landed":
            raise EffectOutcomeUnknown("timeout")
        if point == "after_effect":
            raise Crash
        return receipt


Engine = tuple[WorkflowPort, Callable[[], Awaitable[None]]]
EngineFactory = Callable[[Postgres, AsyncEngine, Shop, Callable[[], datetime]], Awaitable[Engine]]


async def _nothing() -> None:
    return None


async def plain(_: Postgres, db: AsyncEngine, shop: Shop, clock: Callable[[], datetime]) -> Engine:
    return PostgresReturnWorkflows(db, {SITE: ReturnsDesk(shop, WINDOW)}, clock=clock), _nothing


@dataclass
class Run:
    """One scenario's world: the database, the shop, the clock and the engine over them."""

    postgres: Postgres
    factory: EngineFactory
    shop: Shop
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    db: AsyncEngine | None = None
    engine: WorkflowPort | None = None
    cleanup: Callable[[], Awaitable[None]] = _nothing

    def clock(self) -> datetime:
        return self.now

    async def open(self) -> WorkflowPort:
        self.db = create_engine(
            DatabaseSettings(
                url=SecretStr(self.postgres.sync_url(self.postgres.app_url)),
                # The role's connection limit is shared with other test runs on the server.
                pool_size=3,
                max_overflow=0,
            )
        )
        self.engine, self.cleanup = await self.factory(
            self.postgres, self.db, self.shop, self.clock
        )
        return self.engine

    async def close(self) -> None:
        await self.cleanup()
        if self.db is not None:
            await self.db.dispose()


@asynccontextmanager
async def world(
    postgres: Postgres, factory: EngineFactory, case: dict[str, Any]
) -> AsyncIterator[Run]:
    order = case["order"]
    days = order["days"]
    view = OrderView(
        order_id=PROOF.order_id,
        status=order["status"],
        items=tuple(OrderItem(name=i["name"], quantity=i["quantity"]) for i in order["items"]),
        total=1299.0,
        currency="SAR",
        completed_at=None if days is None else datetime.now(UTC) - timedelta(days=days),
    )
    run = Run(postgres, factory, Shop(view, refuse=bool(order.get("refuse"))))
    await run.open()
    assert run.db is not None
    await register_sites(run.db, load_sites())
    try:
        yield run
    finally:
        await run.close()


async def visitor(run: Run) -> Scope:
    assert run.db is not None
    return await PostgresVisitorStore(run.db).create("demo", SITE)


REQUEST = ReturnRequest(proof=PROOF, item=ITEM, quantity=1, reason="damaged")


async def play(postgres: Postgres, factory: EngineFactory, case: dict[str, Any]) -> None:
    """Run one scenario and check its end: the state, its history and the shop's returns."""
    async with world(postgres, factory, case) as run:
        me = await visitor(run)
        workflow_id = ""
        refused = None
        for step in case["steps"]:
            wf = run.engine
            assert wf is not None
            arg: Any
            name, arg = (step, None) if isinstance(step, str) else next(iter(step.items()))
            if name == "start":
                workflow_id = (await wf.start(me, "s1", REQUEST)).workflow_id
            elif name == "confirm":
                await wf.resume(me, workflow_id, UserEvent(type="confirm", key=arg))
            elif name == "cancel":
                await wf.resume(me, workflow_id, UserEvent(type="cancel", key="no"))
            elif name == "confirm_many":
                clicks = [UserEvent(type="confirm", key=f"m{i}") for i in range(arg)]
                await asyncio.gather(*(wf.resume(me, workflow_id, c) for c in clicks))
            elif name == "restart":
                await run.close()
                await run.open()
            elif name == "crash_at":
                run.shop.crash_at = arg
                with pytest.raises(Crash):
                    await wf.resume(me, workflow_id, UserEvent(type="confirm", key="k1"))
            elif name == "wait":
                run.now += timedelta(minutes=arg)
            elif name == "recover":
                await wf.recover(Scope(tenant_id="demo", site_id=SITE))
            elif name == "shop":
                run.shop.orders = [
                    (PROOF, run.shop.orders[0][1].model_copy(update={"status": arg}))
                ]
            elif name == "lose_answer":
                run.shop.lose_answer = arg
            elif name == "shop_down":
                run.shop.down = arg
            elif name == "confirm_as":
                other = await visitor(run)
                with pytest.raises(UnknownWorkflow):
                    await wf.resume(other, workflow_id, UserEvent(type="confirm", key="x"))
                refused = "unknown_workflow"
            else:
                raise AssertionError(f"unknown step {name}")

        assert run.engine is not None
        final = await run.engine.get(me, workflow_id)
        expect = case["expect"]
        assert final.status == expect["status"]
        assert list(final.history) == expect["transitions"]
        if "reason" in expect:
            assert final.reason == expect["reason"]
        assert refused == expect.get("refused")
        held = await run.shop.returns(PROOF)
        assert len(held) == expect["returns"]
        # The shop is asked at most once, except when an answer was lost and the shop, read
        # back, holds no return: then once more, under the same reference.
        assert run.shop.asked <= expect.get("asked", 1)
        if final.status == "completed":
            assert final.receipt is not None and final.receipt.reference == final.workflow_id
            assert [r.reference for r in held] == [final.workflow_id]
