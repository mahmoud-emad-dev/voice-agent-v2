"""The return-request workflow on real PostgreSQL: every returns_v0 scenario, and what the
scenarios cannot say (a lost claim, another tenant, the proof's removal)."""

from datetime import UTC, datetime, timedelta
from typing import Any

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
from vagent.application import returns
from vagent.domain.commerce import CommerceError, OrderItem, OrderProof, OrderView
from vagent.domain.sessions import Scope
from vagent.domain.workflows import ReturnRequest, UnknownWorkflow, UserEvent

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
