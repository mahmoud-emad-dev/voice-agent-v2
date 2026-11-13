"""A visitor reads their own order with the shop's guest proof, and nothing else."""

from datetime import UTC, datetime

import pytest

from vagent.adapters.outbound.commerce.fixture import FixtureCommerce
from vagent.application.services.catalog import CatalogError
from vagent.application.tools.shop import (
    MAX_FAILED_LOOKUPS,
    SHOP_TOOLS,
    LookupOrderArgs,
    lookup_order,
)
from vagent.application.tools.spec import ToolContext
from vagent.application.turn_service import recorded_args as _recorded
from vagent.bootstrap import load_catalogs, load_sites
from vagent.domain.commerce import OrderItem, OrderProof, OrderView
from vagent.domain.sessions import Session

pytestmark = pytest.mark.anyio

CATALOG = load_catalogs(load_sites())["demo-electronics"]
MINE = OrderProof(order_id=53, order_key="wc_order_Abc123xyz", email="me@example.com")
THEIRS = OrderProof(order_id=54, order_key="wc_order_Other999", email="them@example.com")


def view(order_id: int) -> OrderView:
    return OrderView(
        order_id=order_id,
        status="processing",
        items=(OrderItem(name="Mug", quantity=1),),
        total=150,
        currency="EGP",
    )


def context(session_id: str = "s" * 20, shop: bool = True) -> ToolContext:
    commerce = FixtureCommerce(CATALOG.catalog, [(MINE, view(53)), (THEIRS, view(54))])
    session = Session(
        session_id=session_id,
        tenant_id="demo",
        site_id="demo-electronics",
        created_at=datetime.now(UTC),
    )
    return ToolContext(
        site_id="demo-electronics",
        session=session,
        lang="en",
        catalog=CATALOG,
        commerce=commerce if shop else None,
    )


def args(proof: OrderProof, **changes: object) -> LookupOrderArgs:
    fields = {"order_id": proof.order_id, "order_key": proof.order_key, "email": proof.email}
    return LookupOrderArgs.model_validate(fields | changes)


async def test_the_visitor_reads_their_own_order() -> None:
    out = await lookup_order(args(MINE), context())

    assert out.result.order_id == 53 and out.result.items[0].name == "Mug"  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "wrong",
    [
        {"email": "someone@example.com"},
        {"order_key": "wc_order_Zzz999zzz"},
        {"order_key": THEIRS.order_key},  # another order's key
        {"order_id": 54},  # another order, with my key and email
    ],
)
async def test_any_wrong_proof_gets_the_same_answer(wrong: dict[str, object]) -> None:
    with pytest.raises(CatalogError) as refused:
        await lookup_order(args(MINE, **wrong), context(session_id="w" * 20 + str(wrong)[:10]))

    assert refused.value.code == "order_not_found"


async def test_a_conversation_stops_after_a_few_failed_lookups() -> None:
    ctx = context(session_id="guessing-session-01")
    for _ in range(MAX_FAILED_LOOKUPS):
        with pytest.raises(CatalogError):
            await lookup_order(args(MINE, email="guess@example.com"), ctx)

    with pytest.raises(CatalogError) as stopped:
        await lookup_order(args(MINE), ctx)  # even the right proof, now

    assert stopped.value.code == "too_many_attempts"


def test_the_tool_exists_only_with_a_shop_and_its_proof_is_never_recorded() -> None:
    spec = SHOP_TOOLS.get("lookup_order")
    assert spec is not None and spec.requires == frozenset({"shop"})
    assert not context(shop=False).has("shop")
    recorded = _recorded(args(MINE).model_dump())
    assert recorded == {"order_id": 53}  # key and email stay out of records and spans
