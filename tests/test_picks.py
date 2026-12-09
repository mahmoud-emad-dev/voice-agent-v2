"""The store specialists' picks lead a search of their kind and give their reason."""

from typing import Any

import pytest

from tests.test_tools import CATALOG, VOCAB, call, session
from vagent.application.tools.runner import ToolRunner
from vagent.application.tools.shop import SHOP_TOOLS
from vagent.application.tools.spec import ToolContext
from vagent.domain.catalog import Product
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


@pytest.mark.parametrize(("product", "paired"), [(DEAR, [CHEAP.name.en]), (CHEAP, None)])
async def test_what_a_product_goes_with_is_told_with_its_details(
    product: Product, paired: list[str] | None
) -> None:
    ctx = ToolContext(
        site_id="demo-electronics", session=session(), lang="en", catalog=CATALOG, picks=BOOK
    )
    tools = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    details = await call(tools, "get_product", {"product_id": product.id})
    assert details.get("goes_with") == paired


def use(product: str, best: str, uses: list[str], **more: Any) -> Pick:
    return pick(product, best, uses, []).model_copy(update=more)


LEVELS = PickBook(
    pick=[
        use(DEAR.id, "best overall", []),
        use(DEAR.id, "strong for games", ["game*"], type="use_case", trade_off="heavy"),
        use(PHONES[1].id, "games for less", ["game*"], type="use_case"),
        use(CHEAP.id, "cheap", ["cheap"], type="budget", avoid=["camera"]),
    ]
)


async def test_a_need_no_pick_covers_is_not_answered_with_the_general_picks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ "A cheap phone" was answered with the dearest one, a general pick."""
    monkeypatch.setitem(globals(), "BOOK", PickBook(pick=LEVELS.pick[:1]))
    assert (await search("a cheap phone"))[0]["id"] == CHEAP.id


async def test_a_use_comes_before_a_level_and_cheap_puts_its_cheaper_pick_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(globals(), "BOOK", LEVELS)
    first, second, *_ = await search("a cheap phone for games")
    assert [first["pick"], second["pick"]] == [
        "games for less: A reviewer said so.",
        "strong for games: A reviewer said so.",
    ]
    assert second["gives_up"] == "heavy"
    assert "pick" in (await search("a cheap phone"))[0]
    ruled_out = (await search("a cheap phone, camera first"))[0]
    assert not ruled_out.get("pick", "").startswith("cheap")


async def test_a_search_without_a_section_stays_in_the_one_the_visitor_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ "A perfume for work", searched as nothing or as "daily", found a bag and diffusers."""
    monkeypatch.setitem(globals(), "BOOK", LEVELS)
    phones = {p.id for p in PHONES}
    everything = {"category": None}
    assert {p["id"] for p in await search("a smartphone", **everything)} <= phones
    assert {p["id"] for p in await search("smartphones", query="games", **everything)} <= phones
    beside = await search("a case, I have smartphones", query="case", **everything)
    assert not {p["id"] for p in beside} <= phones


async def test_a_use_said_in_words_no_pick_lists_still_brings_its_picks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    book = PickBook(pick=[use(DEAR.id, "camera", ["كاميرا*", "camera*"], trade_off="heavy")])
    monkeypatch.setitem(globals(), "BOOK", book)
    first = (await search("ابي جوال يصور زين"))[0]
    assert (first["id"], first["pick"]) == (DEAR.id, "camera: A reviewer said so.")
    ctx = ToolContext(
        site_id="demo-electronics", session=session(), lang="en", catalog=CATALOG, picks=book
    )
    tools = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    assert (await call(tools, "get_product", {"product_id": DEAR.id}))["gives_up"] == "heavy"


async def test_the_stores_own_list_leads_only_when_asked_and_says_what_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listed = use(
        CHEAP.id, "in our featured selection", ["most popular"],
        type="collection", evidence="merchandising",
    )  # fmt: skip
    monkeypatch.setitem(globals(), "BOOK", PickBook(pick=[listed, pick(DEAR.id, "all", [], [])]))
    ctx = ToolContext(
        site_id="demo-electronics", session=session(), lang="en", catalog=CATALOG, picks=BOOK,
        message="what is most popular here?",
    )  # fmt: skip
    tools = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    asked = await call(tools, "search_products", {"query": "most popular"})
    assert asked["products"][0]["id"] == CHEAP.id and "not sales figures" in asked["note"]
    assert asked["products"][0]["selection_kind"] == "demo_selection"
    assert (await search("the best phone"))[0]["id"] == DEAR.id


async def test_what_a_product_only_works_with_is_said_when_its_pick_does_not_lead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    book = PickBook(pick=[use(CHEAP.id, "games", ["game*"], needs="a USB-C port")])
    monkeypatch.setitem(globals(), "BOOK", book)
    listed = await search("a phone", sort="price_asc", limit=10)
    found = next(p for p in listed if p["id"] == CHEAP.id)
    assert "pick" not in found and found["needs"] == "a USB-C port"
