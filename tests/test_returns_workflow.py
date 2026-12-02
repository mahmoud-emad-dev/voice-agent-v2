"""The return-request workflow on real PostgreSQL: every returns_v0 scenario, and what the
scenarios cannot say (a lost claim, another tenant, the proof's removal)."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy import create_engine, text

from tests.conftest import Postgres
from tests.returns_world import (
    CATALOG,
    ITEM,
    PROOF,
    REQUEST,
    SCENARIOS,
    SITE,
    WINDOW,
    plain,
    play,
    visitor,
    world,
)
from vagent.adapters.outbound.commerce.fixture import FixtureCommerce
from vagent.adapters.outbound.postgres.retention import prune_state
from vagent.application import returns
from vagent.application.ports import StateUnavailable, WorkflowPort
from vagent.bootstrap import load_sites
from vagent.domain.commerce import CommerceError, OrderItem, OrderProof, OrderView
from vagent.domain.sessions import Scope
from vagent.domain.workflows import ReturnRequest, UnknownWorkflow, UserEvent, WorkflowState

pytestmark = pytest.mark.anyio

HAPPY = SCENARIOS[0]
CONFIRM = UserEvent(type="confirm", key="k1")


@pytest.mark.parametrize("case", SCENARIOS, ids=[c["id"] for c in SCENARIOS])
async def test_returns_v0(postgres: Postgres, case: dict[str, Any]) -> None:
    await play(postgres, plain, case)


async def test_a_click_that_lost_its_claim_does_not_send(postgres: Postgres) -> None:
    async with world(postgres, plain, HAPPY) as run:
        assert run.engine is not None
        engine, me = run.engine, await visitor(run)
        workflow = await engine.start(me, "s1", REQUEST)

        async def slow_shop() -> None:
            # The first click waits on the shop for longer than its claim lasts; a second
            # click takes over and finishes before the first hears back.
            run.now += timedelta(minutes=2)
            second = UserEvent(type="confirm", key="k2")
            assert (await engine.resume(me, workflow.workflow_id, second)).status == "completed"
            run.shop._returns.clear()  # so only the claim, not the shop's check, can stop it

        run.shop.before_order = slow_shop
        late = await engine.resume(me, workflow.workflow_id, CONFIRM)
        assert late.status == "completed"
        assert run.shop.asked == 1


async def test_a_workflow_is_unknown_outside_its_tenant_site_and_visitor(
    postgres: Postgres,
) -> None:
    async with world(postgres, plain, HAPPY) as run:
        assert run.engine is not None
        me = await visitor(run)
        workflow = await run.engine.start(me, "s1", REQUEST)
        for other in (
            await visitor(run),
            Scope(tenant_id="other", site_id=SITE, visitor_id=me.visitor_id),
            Scope(tenant_id=me.tenant_id, site_id="demo-perfume", visitor_id=me.visitor_id),
        ):
            with pytest.raises(UnknownWorkflow):
                await run.engine.get(other, workflow.workflow_id)
            for answer in ("confirm", "cancel"):
                with pytest.raises(UnknownWorkflow):
                    await run.engine.resume(
                        other, workflow.workflow_id, UserEvent(type=answer, key="x")
                    )
        assert run.shop.asked == 0
        assert (await run.engine.get(me, workflow.workflow_id)).status == "awaiting_confirmation"

    # Row-level security underneath: the service role's own SQL, scoped to another tenant.
    service = create_engine(postgres.app_url)
    with service.begin() as db:
        db.execute(text("SELECT set_config('vagent.tenant_id', 'other', true)"))
        db.execute(text("SELECT set_config('vagent.site_id', :s, true)"), {"s": SITE})
        assert db.scalar(text("SELECT count(*) FROM workflows")) == 0
    service.dispose()


@pytest.mark.parametrize("end", ["confirm", "cancel", "refused"])
async def test_a_final_workflow_keeps_no_order_proof(postgres: Postgres, end: str) -> None:
    case = next(c for c in SCENARIOS if c["id"] == ("w06" if end == "refused" else "w01"))
    async with world(postgres, plain, case) as run:
        assert run.engine is not None
        me = await visitor(run)
        state = await run.engine.start(me, "s1", REQUEST)
        if end != "refused":
            state = await run.engine.resume(
                me, state.workflow_id, UserEvent.model_validate({"type": end, "key": "k"})
            )
        assert state.final and state.request is None
    owner = create_engine(postgres.owner_url)
    with owner.connect() as db:
        stored = str(db.execute(text("SELECT to_jsonb(w) FROM workflows w")).scalar_one())
    owner.dispose()
    assert ITEM in stored
    assert PROOF.email not in stored and PROOF.order_key not in stored


class _Down(FixtureCommerce):
    async def order(self, proof: OrderProof) -> OrderView | None:
        raise CommerceError("unavailable", "timeout")


@pytest.mark.parametrize(
    ("request_", "shop", "reason"),
    [
        (REQUEST.model_copy(update={"quantity": 2}), None, "too_many"),
        (
            REQUEST.model_copy(update={"proof": PROOF.model_copy(update={"order_id": 7})}),
            None,
            "order_not_found",
        ),
        (REQUEST, _Down(CATALOG), "shop_unavailable"),
    ],
)
async def test_check_says_why_a_return_cannot_be_made(
    request_: ReturnRequest, shop: FixtureCommerce | None, reason: str
) -> None:
    now = datetime.now(UTC)
    order = OrderView(
        order_id=PROOF.order_id,
        status="completed",
        items=(OrderItem(name=ITEM, quantity=1),),
        total=1299.0,
        currency="SAR",
        completed_at=now - timedelta(days=1),
    )
    found = await returns.check(
        shop or FixtureCommerce(CATALOG, [(PROOF, order)]), request_, WINDOW, now
    )
    assert found == reason


async def test_the_prune_closes_unanswered_requests_and_deletes_old_final_ones(
    postgres: Postgres,
) -> None:
    async with world(postgres, plain, HAPPY) as run:
        assert run.engine is not None and run.db is not None
        me = await visitor(run)
        old = (await run.engine.start(me, "old", REQUEST)).workflow_id
        await run.engine.resume(me, old, UserEvent(type="cancel", key="k"))
        ignored = (await run.engine.start(me, "ignored", REQUEST)).workflow_id
        clicked = (await run.engine.start(me, "clicked", REQUEST)).workflow_id
        fresh = (await run.engine.start(me, "fresh", REQUEST)).workflow_id
        pending = (await run.engine.start(me, "pending", REQUEST)).workflow_id
        run.shop.lose_answer = "dropped"
        await run.engine.resume(me, pending, CONFIRM)
        owner = create_engine(postgres.owner_url)
        with owner.begin() as db:
            db.execute(
                text(
                    "UPDATE workflows SET expires_at = now() - interval '1 s'"
                    " WHERE session_id <> 'fresh'"
                )
            )
            db.execute(
                text(
                    "UPDATE workflows SET updated_at = now() - interval '31 days'"
                    " WHERE session_id IN ('old', 'pending')"
                )
            )
            db.execute(
                text(
                    "UPDATE workflows SET claim_until = now() + interval '1 min'"
                    " WHERE session_id = 'clicked'"
                )
            )
        owner.dispose()

        result = await prune_state(run.db, visitor_days=30)

        assert (result.returns, result.returns_expired) == (1, 1)
        with pytest.raises(UnknownWorkflow):
            await run.engine.get(me, old)
        closed = await run.engine.get(me, ignored)
        assert (closed.status, closed.request) == ("expired", None)
        assert (await run.engine.get(me, clicked)).status == "awaiting_confirmation"
        assert (await run.engine.get(me, fresh)).status == "awaiting_confirmation"
        # Nobody knows yet what the shop did with this one: kept, however old.
        assert (await run.engine.get(me, pending)).status == "effect_pending"


async def test_recovery_runs_by_itself_and_outlives_an_outage(postgres: Postgres) -> None:
    async with world(postgres, plain, HAPPY) as run:
        assert run.engine is not None
        engine, me = run.engine, await visitor(run)
        workflow = await engine.start(me, "s1", REQUEST)
        run.shop.lose_answer = "landed"
        await engine.resume(me, workflow.workflow_id, CONFIRM)
        run.now += timedelta(minutes=2)
        calls, recovered = 0, asyncio.Event()

        class Flaky:
            async def recover(self, scope: Scope) -> list[WorkflowState]:
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise StateUnavailable("restarting")
                if calls == 2:
                    raise RuntimeError("a bad row")
                moved = await engine.recover(scope)
                recovered.set()
                return moved

        loop = asyncio.create_task(
            returns.run_recovery({SITE: cast(WorkflowPort, Flaky())}, load_sites(), 0.01)
        )
        async with asyncio.timeout(10):
            await recovered.wait()
        loop.cancel()
        assert (await engine.get(me, workflow.workflow_id)).status == "completed"
        assert run.shop.asked == 1


async def test_checking_a_return_answers_from_the_shops_rules_and_starts_nothing(
    postgres: Postgres,
) -> None:
    async with world(postgres, plain, HAPPY) as run:
        assert run.engine is not None
        me = await visitor(run)
        found = await run.engine.check(me, REQUEST)
        assert not isinstance(found, str) and found.item == ITEM
        too_many = REQUEST.model_copy(update={"quantity": 9})
        assert await run.engine.check(me, too_many) == "too_many"
        run.shop.down = True
        assert await run.engine.check(me, REQUEST) == "shop_unavailable"
        # Nothing was started or sent: the same return can still be requested.
        run.shop.down = False
        assert run.shop.asked == 0
        assert (await run.engine.start(me, "s1", REQUEST)).status == "awaiting_confirmation"
