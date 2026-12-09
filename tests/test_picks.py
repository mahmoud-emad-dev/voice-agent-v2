"""The store specialists' picks lead a search of their kind and give their reason."""

from typing import Any

import pytest

from tests.test_tools import CATALOG, VOCAB, call, session
from vagent.application.tools.runner import ToolRunner
from vagent.application.tools.shop import SHOP_TOOLS
from vagent.application.tools.spec import ToolContext
from vagent.domain.picks import Pick, PickBook

pytestmark = pytest.mark.anyio

PHONES = sorted(
    (p for p in CATALOG.catalog.products if p.category == "smartphones" and p.in_stock),
    key=lambda p: p.price,
)
CHEAP, DEAR = PHONES[0], PHONES[-1]


def pick(product: str, best: str, uses: list[str], goes_with: list[str]) -> Pick:
    return Pick(
        product=product, best=best, uses=uses, goes_with=goes_with,
        why="A reviewer said so.", sources=["https://example.com/review"],
    )  # fmt: skip


BOOK = PickBook(
    pick=[
        pick(DEAR.id, "best overall", [], [CHEAP.id]),
        pick(CHEAP.id, "best for games", ["العاب", "game*"], []),
        pick("GONE-1", "best value", [], []),  # left the catalog: never offered
    ]
)


async def search(message: str, **args: Any) -> list[dict[str, Any]]:
    ctx = ToolContext(
        site_id="demo-electronics", session=session(), lang="en", message=message,
        catalog=CATALOG, picks=BOOK,
    )  # fmt: skip
    tools = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    result = await call(tools, "search_products", {"category": "smartphones", **args})
    return list(result["products"])


async def test_a_pick_leads_its_kind_and_a_named_use_brings_its_own() -> None:
    first, *others = await search("the best phone")
    assert first["id"] == DEAR.id
    assert first["pick"] == "best overall: A reviewer said so."
    assert first["goes_with"] == [CHEAP.name.en]
    assert not any("pick" in p for p in others)
    assert (await search("جوال للالعاب"))[0]["pick"].startswith("best for games")


async def test_a_pick_never_breaks_a_budget_or_an_order_the_visitor_asked_for() -> None:
    within = await search("a phone", max_price=CHEAP.price)
    assert DEAR.id not in [p["id"] for p in within]
    cheapest = await search("the cheapest phone", sort="price_asc")
    assert cheapest[0]["id"] == CHEAP.id
