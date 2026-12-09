"""The same request gives the same page commands on the full and the compact tool surface."""

from typing import Any

import pytest

from tests.test_tool_surface import FULL, PHONE, SURFACE
from tests.test_tools import CATALOG, POLICIES, VOCAB, session
from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.cart import CartService
from vagent.application.interaction import InteractionDispatcher
from vagent.application.ports import ToolCall
from vagent.application.tools.context import CONTEXT_TOOLS
from vagent.application.tools.runner import ToolRunner
from vagent.application.tools.spec import ToolContext
from vagent.domain.page import PageState

pytestmark = pytest.mark.anyio
Call = tuple[str, dict[str, Any]]
LISTING = PageState.model_validate(
    {"view": "listing", "route": "/c/phones", "visible": [{"position": 1, "id": PHONE}]}
)
WORKSPACE = LISTING.model_copy(update={"mode": "expanded"})
SEARCH = {"category": "smartphones", "brand": "samsung", "sort": "price_asc"}
OTHER = "NB-PH-002"
# What the visitor asked for: the calls on each surface, and whether they asked to see a page.
REQUESTS: list[tuple[str, list[Call], list[Call], bool]] = [
    ("find", [("search_products", SEARCH)], [("discover_products", SEARCH)], False),
    (
        "facts of one on the page",
        [("get_product", {"product_id": PHONE})],
        [("get_product", {"product_id": PHONE})],
        False,
    ),
    (
        "policy question",
        [("get_policy", {"topic": "returns"})],
        [("get_policy", {"topic": "returns"})],
        False,
    ),
    (
        "open the details",
        [("open_quick_view", {"product_id": OTHER})],
        [("open_page", {"page": "quick_view", "product_id": OTHER})],
        True,
    ),
    (
        "open a section",
        [("open_page", {"page": "category", "category": "laptops"})],
        [("open_page", {"page": "category", "category": "laptops"})],
        True,
    ),
    (
        "add",
        [("propose_add_to_cart", {"product_id": PHONE, "variant": "512", "quantity": 1})],
        [("update_cart", {"action": "add", "product_id": PHONE, "variant": "512", "quantity": 1})],
        False,
    ),
]
MOVES = {"navigate", "go_to_page"}


async def commands(calls: list[Call], page: PageState, compact: bool) -> list[Any]:
    store = InMemorySessionStore(idle_ttl_s=60, max_sessions=2)
    visitor = await store.create(session().key.scope)
    context = ToolContext(
        site_id="demo-electronics",
        session=visitor.model_copy(update={"page": page}),
        lang="en",
        catalog=CATALOG,
        policies=POLICIES,
        cart=CartService(store),
    )
    registry = FULL + CONTEXT_TOOLS if compact else FULL
    runner = ToolRunner(registry, max_rounds=6, surface=SURFACE if compact else None)
    tools = runner.for_turn(context, VOCAB, None)
    dispatcher = InteractionDispatcher(catalog=CATALOG, currency="SAR", page=page)
    for i, (name, args) in enumerate(calls):
        await tools([ToolCall(f"c{i}", name, args)])
        assert tools.executions[-1].status == "ok", (name, tools.executions[-1])
        dispatcher.on_events(tools.executions[-1].events)
    # An offer's id is new each time; everything else is compared.
    return [c.model_dump(exclude={"proposal_id"}) for c in dispatcher.commands]


@pytest.mark.parametrize("page", [LISTING, WORKSPACE], ids=["on the page", "expanded"])
@pytest.mark.parametrize(("asked", "full", "compact", "to_see"), REQUESTS)
async def test_both_surfaces_give_the_same_page_commands(
    asked: str, full: list[Call], compact: list[Call], to_see: bool, page: PageState
) -> None:
    sent = await commands(full, page, compact=False)
    assert await commands(compact, page, compact=True) == sent
    # Another page opens only when the visitor asked to see it.
    assert to_see or not {c["type"] for c in sent} & MOVES
    assert not to_see or sent
