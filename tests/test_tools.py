"""ToolRunner and the shop tools: each failure layer gets its own status, never a crash."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.cart import CartService
from vagent.application.interaction import InteractionDispatcher
from vagent.application.ports import ToolCall
from vagent.application.services.catalog import CatalogService
from vagent.application.tools.quick_view import QUICK_VIEW_TOOLS
from vagent.application.tools.runner import ToolLoopLimit, ToolRunner, TurnTools
from vagent.application.tools.shop import SHOP_TOOLS, SearchProductsArgs, site_vocab
from vagent.application.tools.spec import (
    ToolContext,
    ToolOutput,
    ToolRegistry,
    ToolSpec,
    flat_schema,
)
from vagent.bootstrap import FIXTURE_DIR, load_catalogs, load_sites
from vagent.domain.cart import Cart, CartLine
from vagent.domain.catalog import PolicyBook
from vagent.domain.checkout import PLACE_ORDER_S
from vagent.domain.events import ProductsFound
from vagent.domain.page import PageState
from vagent.domain.sessions import Scope, Session
from vagent.domain.ui_commands import UI_COMMAND_TYPES, UICommand

CATALOG = load_catalogs(load_sites())["demo-electronics"]
POLICIES = PolicyBook.model_validate_json(
    (FIXTURE_DIR / "demo-electronics" / "policies.json").read_text(encoding="utf-8")
)
VOCAB = site_vocab(CATALOG, POLICIES)
pytestmark = pytest.mark.anyio


def session(cart: Cart | None = None) -> Session:
    return Session(
        session_id="s" * 16,
        tenant_id="demo",
        site_id="demo-electronics",
        created_at=datetime.now(UTC),
        cart=cart or Cart(),
    )


def tools(
    registry: ToolRegistry = SHOP_TOOLS, *, max_rounds: int = 3, catalog: bool = True, **kw: Any
) -> TurnTools:
    ctx = ToolContext(
        site_id="demo-electronics",
        session=kw.get("sess") or session(),
        lang="en",
        catalog=CATALOG if catalog else None,
        policies=POLICIES if catalog else None,
    )
    return ToolRunner(registry, max_rounds=max_rounds).for_turn(ctx, VOCAB)


async def call(
    t: TurnTools, name: str, args: dict[str, Any] | str, cid: str = "c1"
) -> dict[str, Any]:
    (reply,) = await t([ToolCall(cid, name, args)])
    return dict(reply.content)


def test_declarations_are_flat_with_site_enums() -> None:
    decls = {d.name: d.parameters for d in tools().declarations}
    search = decls["search_products"]

    assert set(decls) == {"search_products", "get_product", "get_policy", "get_cart", "open_page"}
    assert search["required"] == ["purpose"]  # every search field is optional
    assert "laptops" in search["properties"]["category"]["enum"]
    assert search["properties"]["sort"]["enum"][:2] == ["featured", "price_asc"]
    assert search["properties"]["limit"] == {
        "type": "integer", "description": "Products to return.", "minimum": 1, "maximum": 10
    }  # fmt: skip
    assert decls["get_policy"]["required"] == ["topic"]
    assert "anyOf" not in str(decls) and "title" not in str(decls)


def test_without_shop_data_no_tools_are_offered() -> None:
    assert tools(catalog=False).declarations == []


async def test_quick_view_tools_request_typed_commands_without_cart_effects() -> None:
    t = tools(QUICK_VIEW_TOOLS, max_rounds=10)
    d = InteractionDispatcher(catalog=CATALOG, currency="SAR", page=None)
    adapter: TypeAdapter[UICommand] = TypeAdapter(UICommand)
    product = next(p for p in CATALOG.catalog.products if p.variants and p.specs)
    pid: dict[str, object] = {"product_id": product.id}
    commands: dict[str, dict[str, object]] = {
        "open_quick_view": {},
        "focus_spec": {"spec": next(iter(product.specs))},
        "show_image": {"image": 2},
        "select_variant": {"variant_id": product.variants[0].sku},
        "switch_tab": {"tab": "specs"},
        "open_product_page": {},
        "close_quick_view": {},
    }
    assert set(commands) <= UI_COMMAND_TYPES
    assert {decl.name for decl in t.declarations} == set(commands)
    for action, extra in commands.items():
        result = await call(t, action, pid | extra, cid=action)
        assert result["requested"] == action and "shown" not in result
        if action == "open_quick_view":
            assert result["variants"][product.variants[0].sku] == product.variants[0].options
        (command,) = d.on_events(t.executions[-1].events)
        assert command == adapter.validate_python({"type": action} | pid | extra)
    assert d.on_reply(product.name.en, final=True) == []
    assert t.context.session.cart == Cart()

    bad_variant = await call(t, "select_variant", pid | {"variant_id": "not-its-sku"}, "bad-id")
    assert bad_variant["error"] == "choose_option" and not t.executions[-1].events
    unknown = await call(t, "open_quick_view", {"product_id": "unknown"}, "unknown")
    assert unknown["error"] == "unknown_product" and not t.executions[-1].events
    invalid = await call(t, "show_image", pid | {"image": 0}, "invalid")
    assert invalid["error"] == "invalid_arguments" and not t.executions[-1].events
    with pytest.raises(ValidationError):
        adapter.validate_python({"type": "show_image", **pid, "image": 1, "url": "/photo"})


async def test_an_image_or_spec_needs_an_open_preview_of_that_product() -> None:
    """show_image on a product page with no preview failed in the browser while the voice said
    the photos were shown: refused until a preview of that product is open."""
    product, other = [p for p in CATALOG.catalog.products if p.specs][:2]
    pid = {"product_id": product.id}
    refused = await call(tools(QUICK_VIEW_TOOLS), "show_image", pid | {"image": 2})
    assert refused["error"] == "preview_not_open" and "open_quick_view" in refused["hint"]

    def on_page(open_id: str) -> Session:
        page = PageState(view="product", route="/p", quick_view={"product_id": open_id})
        return session().model_copy(update={"page": page})

    elsewhere = tools(QUICK_VIEW_TOOLS, sess=on_page(other.id))
    assert (await call(elsewhere, "show_image", pid | {"image": 2}))["error"] == "preview_not_open"
    shown = tools(QUICK_VIEW_TOOLS, sess=on_page(product.id))
    assert (await call(shown, "show_image", pid | {"image": 2}))["requested"] == "show_image"


async def test_search_returns_compact_products_and_the_filters_applied() -> None:
    t = tools()
    content = await call(
        t,
        "search_products",
        {"category": "smartphones", "brand": "Samsung", "max_price": 2500, "sort": "price_asc"},
    )

    assert content["applied"] == {
        "category": "smartphones", "brand": "samsung", "max_price": 2500, "sort": "price_asc"
    }  # fmt: skip
    prices = [p["price"] for p in content["products"]]
    assert prices == sorted(prices) and all(p <= 2500 for p in prices)
    assert set(content["products"][0]) <= {
        "id", "name", "price", "price_in_words", "was", "colors", "key", "stock"
    }  # fmt: skip
    assert t.executions[0].status == "ok"
    assert t.executions[0].args == {
        "category": "smartphones",
        "brand": "Samsung",
        "max_price": 2500.0,
        "sort": "price_asc",
        "limit": 5,
    }


async def test_nulls_for_optional_fields_mean_not_given() -> None:
    content = await call(
        tools(), "search_products", {"query": "earbuds", "brand": None, "sort": None}
    )
    assert content["total"] > 0


async def test_no_results_tell_the_model_not_to_invent() -> None:
    content = await call(tools(), "search_products", {"category": "laptops", "max_price": 10})
    assert content["total"] == 0 and "do not suggest" in content["note"]


@pytest.mark.parametrize(
    ("args", "wanted"),
    [
        ({"colour": "red"}, "colour: Extra inputs are not permitted"),
        ({"sort": "cheapest"}, "sort: Input should be"),
        ({"limit": "many"}, "limit: Input should be a valid integer"),
        ("{not json", "arguments are not valid JSON"),
    ],
)
async def test_structural_errors_are_invalid_args(args: dict[str, Any] | str, wanted: str) -> None:
    t = tools()
    content = await call(t, "search_products", args)

    assert content["error"] == "invalid_arguments" and wanted in content["hint"]
    assert t.executions[0].status == "invalid_args" and t.executions[0].args is None


async def test_missing_required_argument() -> None:
    content = await call(tools(), "get_product", {})
    assert "product_id: Field required" in content["hint"]


async def test_unknown_brand_and_unknown_product_are_reported() -> None:
    t = tools()
    brand = await call(t, "search_products", {"brand": "Lenovo"}, "c1")
    product = await call(t, "get_product", {"product_id": "NB-XX-999"}, "c2")

    assert brand["not_found"] == ["Lenovo"] and brand["products"] == []
    assert product["error"] == "unknown_product"
    assert [e.status for e in t.executions] == ["ok", "not_found"]


async def test_unknown_tool() -> None:
    t = tools()
    content = await call(t, "delete_everything", {})
    assert content["error"] == "unknown_tool" and t.executions[0].status == "unknown_tool"


async def test_a_tool_the_site_cannot_serve_is_unknown_to_its_model() -> None:
    content = await call(tools(catalog=False), "search_products", {})
    assert content["error"] == "unknown_tool"


async def test_get_product_gives_full_facts() -> None:
    content = await call(tools(), "get_product", {"product_id": "nb-ph-001"})
    assert (
        content["id"] == "NB-PH-001" and content["price"] == 4699 and content["price_max"] == 6199
    )
    assert (
        content["options"] == {"storage": ["256", "512", "1024"]}
        and content["warranty_months"] == 24
    )


async def test_get_policy_and_cart() -> None:
    line = CartLine(
        product_id="NB-PH-001", sku="NB-PH-001-256", name="Galaxy", quantity=2, unit_price=10
    )
    t = tools(sess=session(Cart(lines=(line,))))
    policy = await call(t, "get_policy", {"topic": "shipping"}, "c1")
    unknown = await call(t, "get_policy", {"topic": "jobs"}, "c2")
    cart = await call(t, "get_cart", {}, "c3")
    cart.pop("last_round")

    assert "299" in policy["summary"] and policy["sections"]
    assert unknown["error"] == "unknown_topic"
    assert cart == {
        "items": [
            {
                "product_id": "NB-PH-001",
                "name": "Galaxy",
                "quantity": 2,
                "unit_price": 10.0,
                "unit_price_in_words": "ten",
            }
        ],
        "count": 2,
        "subtotal": 20.0,
        "subtotal_in_words": "twenty",
    }


async def test_duplicate_calls_return_the_earlier_result_without_running_again() -> None:
    t = tools()
    first = await call(t, "search_products", {"query": "earbuds"}, "c1")
    same_args = await call(t, "search_products", {"query": "earbuds"}, "c2")
    same_id = await call(t, "search_products", {"query": "laptop"}, "c1")

    assert same_args["products"] == first["products"] and "note" in same_args
    assert same_id["products"] == first["products"]  # a provider re-sending call c1
    assert [e.status for e in t.executions] == ["ok", "duplicate", "duplicate"]


class _NoArgs(BaseModel):
    pass


def _spec(handler: Any, timeout_s: float = 2.0) -> ToolRegistry:
    return ToolRegistry(
        (ToolSpec("t", "test", _NoArgs, "read", "catalog", handler, timeout_s=timeout_s),)
    )


async def test_timeouts_and_crashes_are_contained() -> None:
    async def slow(args: _NoArgs, ctx: ToolContext) -> ToolOutput:
        await asyncio.sleep(1)
        raise AssertionError

    async def broken(args: _NoArgs, ctx: ToolContext) -> ToolOutput:
        raise RuntimeError("secret internal detail")

    timed_out = await call(tools(_spec(slow, timeout_s=0.01)), "t", {})
    crashed = await call(tools(_spec(broken)), "t", {})

    assert timed_out["error"] == "timeout"
    assert crashed == {"error": "internal_error", "hint": "the tool failed; do not retry"}


async def test_round_limit_then_hard_stop() -> None:
    t = tools(max_rounds=1)
    last = await call(t, "get_cart", {}, "c1")
    assert t.exhausted
    assert "answer the visitor now" in last["last_round"]
    limited = await call(t, "get_cart", {}, "c2")

    assert limited["error"] == "tool_limit"
    for again in ("c3", "c4"):  # told again, not ended: the visitor still gets an answer
        assert (await call(t, "get_cart", {}, again))["error"] == "tool_limit"
    with pytest.raises(ToolLoopLimit):
        await call(t, "get_cart", {}, "c3")


def test_search_args_reject_unknown_fields_and_keep_defaults() -> None:
    assert SearchProductsArgs().limit == 5
    with pytest.raises(ValueError, match="Extra inputs"):
        SearchProductsArgs.model_validate({"page": 2})


async def test_ok_calls_emit_verified_events_and_failures_none() -> None:
    t = tools()
    await call(t, "search_products", {"category": "smartwatches"}, "c1")
    await call(t, "get_product", {"product_id": "NB-XX-1"}, "c2")
    await call(t, "get_product", {"product_id": "NB-SW-001"}, "c3")

    found, viewed = t.events
    assert found.kind == "products_found" and found.total == 2
    assert found.search.category == "smartwatches" and found.search.sort == "featured"
    assert viewed.kind == "product_viewed" and viewed.product_id == "NB-SW-001"


async def test_a_proposal_says_plainly_that_nothing_was_added() -> None:
    # A model asked again after a typed "yes, confirm" read the status alone as success.
    store = InMemorySessionStore(idle_ttl_s=600, max_sessions=10)
    sess = await store.create(Scope(tenant_id="demo", site_id="demo-electronics"))
    ctx = ToolContext(
        site_id="demo-electronics",
        session=sess,
        lang="ar",
        catalog=CATALOG,
        policies=POLICIES,
        cart=CartService(store),
    )
    t = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    offer = await call(t, "propose_add_to_cart", {"product_id": "NB-PH-001", "variant": "256"})
    assert offer["status"] == "awaiting_visitor_confirmation"
    assert offer["added_to_cart"] is False
    assert offer["note"].startswith("NOT added to the cart")
    assert offer["ask"].startswith("أضيف لك") and offer["name"] in offer["ask"]
    assert offer["unit_price_in_words"]
    stored = await store.get(sess.key.scope, sess.session_id)
    assert stored is not None and stored.cart.count == 0


def test_only_the_edit_tools_can_change_the_cart_or_order() -> None:
    # The model may read and propose; only the edit tools below have an effect.
    authority = {spec.name: spec.authority for spec in SHOP_TOOLS.specs}
    assert set(authority.values()) <= {"read", "proposal", "edit"}
    # edit: reversible line edits, and confirm_order / confirm_add_to_cart, which act only
    # when the visitor's own next turn says yes (domain/spoken_confirmation decides).
    assert [name for name, a in authority.items() if a == "edit"] == [
        "edit_cart",
        "fill_checkout",  # the details and the payment they named; never the order
        "confirm_order",
        "confirm_add_to_cart",
    ]
    assert [name for name, a in authority.items() if a == "proposal"] == [
        "propose_add_to_cart",
        "request_return",
    ]


async def test_open_page_checks_what_it_names_and_only_shows_a_page() -> None:
    t = tools()

    product = await call(
        t, "open_page", {"page": "product", "product_id": "nb-ph-001", "variant": "512"}
    )
    category = await call(t, "open_page", {"page": "category", "category": "laptops"}, "c2")
    cart = await call(t, "open_page", {"page": "cart_page"}, "c3")  # the full page

    assert product["product"] == "Samsung Galaxy S23 Ultra"
    assert product["options"] == {"storage": "512"}
    assert (category["category"], cart["shown"]) == ("laptops", "cart")
    events = [e for x in t.executions for e in x.events]
    assert [(e.page, e.product_id, e.options) for e in events] == [  # type: ignore[union-attr]
        ("product", "NB-PH-001", {"storage": "512"}),
        ("category", None, {}),
        ("cart", None, {}),
    ]


async def test_open_the_cart_is_the_shops_side_cart_not_its_page() -> None:
    from vagent.adapters.outbound.session.memory import InMemorySessionStore
    from vagent.application.cart import CartService
    from vagent.domain.events import CartViewed

    store = InMemorySessionStore(idle_ttl_s=60, max_sessions=2)
    sess = await store.create(session().key.scope)
    ctx = ToolContext(
        site_id="demo-electronics", session=sess, lang="en", catalog=CATALOG,
        cart=CartService(store),
    )  # fmt: skip
    t = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    await call(t, "open_page", {"page": "cart"})
    (event,) = t.executions[-1].events
    assert isinstance(event, CartViewed)  # -> open_cart: the drawer


@pytest.mark.parametrize(
    "args",
    [
        {"page": "product"},  # which product?
        {"page": "product", "product_id": "NB-XX-999"},
        {"page": "product", "product_id": "NB-PH-001", "variant": "purple 64"},
        {"page": "category", "category": "spaceships"},
    ],
)
async def test_open_page_refuses_what_the_shop_does_not_have(args: dict[str, Any]) -> None:
    t = tools()

    reply = await call(t, "open_page", args)

    assert reply["error"] and t.executions[0].status in ("rejected", "not_found")
    assert not [e for x in t.executions for e in x.events]


async def test_a_product_named_without_its_brand_overrides_a_category_word_in_the_message() -> None:
    # "ساعة" is "hour" here, not a watch: the query names a phone, so no watch filter.
    ctx = ToolContext(
        site_id="demo-electronics",
        session=session(),
        lang="ar",
        message="كم ساعة تدوم بطارية Galaxy S23 Ultra؟",
        catalog=CATALOG,
        policies=POLICIES,
    )
    t = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    found = await call(t, "search_products", {"query": "Galaxy S23 Ultra"})
    assert "category" not in found["applied"]
    assert found["products"][0]["id"] == "NB-PH-001"
    assert [p.id for p in CATALOG.named_in("galaxy s23 ultra battery")] == ["NB-PH-001"]
    # A model's shorter query ("MacBook Air" for "Apple MacBook Air 13-inch (M2)") too.
    found = await call(
        ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(
            ToolContext(
                site_id="demo-electronics",
                session=session(),
                lang="ar",
                message="كم ساعة تدوم بطارية ماك بوك اير؟",
                catalog=CATALOG,
                policies=POLICIES,
            ),
            VOCAB,
        ),
        "search_products",
        {"query": "MacBook Air"},
    )
    assert "category" not in found["applied"] and found["products"][0]["id"] == "NB-LP-001"
    # A bare model code ("WF-1000XM4", a word of "Sony WF-1000XM4"), but not a size ("256GB").
    assert [p.name.en for p in CATALOG.name_part("WF-1000XM4")] == ["Sony WF-1000XM4"]
    assert CATALOG.name_part("256GB") == [] and CATALOG.name_part("5G") == []


async def test_a_budget_holds_for_the_later_searches_of_the_same_turn() -> None:
    t = tools()
    first = await call(t, "search_products", {"category": "smartphones", "max_price": 3000}, "c1")
    again = await call(
        t, "search_products", {"category": "smartphones", "sort": "price_desc"}, "c2"
    )
    other = await call(t, "search_products", {"category": "laptops"}, "c3")
    assert first["applied"]["max_price"] == again["applied"]["max_price"] == 3000
    assert all(p["price"] <= 3000 for p in again["products"]) and again["products"]
    assert "max_price" not in other["applied"]
    assert (
        "max_price"
        not in (await call(tools(), "search_products", {"category": "smartphones"}))["applied"]
    )


async def test_an_arabic_turn_gets_the_shops_arabic_names() -> None:
    arabic = ToolContext(site_id="demo-electronics", session=session(), lang="ar", catalog=CATALOG)
    t = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(arabic, VOCAB)
    found = await call(t, "search_products", {"query": "Sony WH-1000XM3"})
    assert found["products"][0]["name_ar"] == "سماعات Sony WH-1000XM3"
    english = await call(tools(), "search_products", {"query": "Sony WH-1000XM3"})
    assert "name_ar" not in english["products"][0]  # English turns: no second name


def test_placing_an_order_outlasts_the_shops_own_checkout_limit() -> None:
    # A shop takes seconds to place an order; the default 2 s cut the send off midway.
    spec = next(s for s in SHOP_TOOLS.specs if s.name == "confirm_order")
    assert spec.limit_s(live_shop=True) > PLACE_ORDER_S
    assert spec.limit_s(live_shop=False) == 2.0  # quick: it stays with the voice model


def test_a_cart_tool_waits_longer_only_on_a_live_shop() -> None:
    # The 2 s limit cut a cart add the shop then made, and the visitor was told
    # it failed. Without a shop the tool stays quick (the execution policy reads timeout_s).
    for name in ("propose_add_to_cart", "confirm_add_to_cart", "edit_cart", "review_order"):
        spec = SHOP_TOOLS.get(name)
        assert spec is not None
        assert spec.limit_s(live_shop=True) >= 6.0 and spec.limit_s(live_shop=False) == 2.0


@pytest.mark.parametrize("count", [0, 12])
def test_sorting_by_rating_is_offered_only_where_products_are_rated(count: int) -> None:
    rows = [p.model_copy(update={"rating_count": count}) for p in CATALOG.catalog.products]
    shop = CatalogService(CATALOG.catalog.model_copy(update={"products": rows}))
    offered = site_vocab(shop, POLICIES)["sort"]
    assert ("rating" in offered) is (count > 0)
    assert "price_asc" in offered


def test_a_search_always_asks_the_model_whether_the_page_should_list_it() -> None:
    schema = flat_schema(SearchProductsArgs, {})
    assert schema["required"] == ["purpose"]
    assert SearchProductsArgs(query="car charger").purpose is None  # still a valid call


@pytest.mark.parametrize(
    ("message", "purpose"),
    [
        ("كم أرخص لابتوب عندكم؟ بس أبي أعرف", "inform"),
        ("just asking, do you sell drones?", "inform"),
        ("أبي لابتوب للهندسة", "recommend"),
    ],
)
async def test_who_only_wants_to_know_keeps_their_page(message: str, purpose: str) -> None:
    ctx = replace(tools().context, message=message)
    t = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    await call(t, "search_products", {"category": "laptops", "purpose": "recommend"})
    (event,) = t.executions[0].events
    assert isinstance(event, ProductsFound) and event.purpose == purpose
