"""Agent cart edits and the order review: the shop's cart changes, an order never does."""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_tools import CATALOG, VOCAB, call, session
from vagent.adapters.outbound.commerce.woocommerce import checkout_view
from vagent.application.checkout import CheckoutService
from vagent.application.interaction import InteractionDispatcher
from vagent.application.services.catalog import CatalogService
from vagent.application.tools.runner import ToolRunner, TurnTools
from vagent.application.tools.shop import SHOP_TOOLS
from vagent.application.tools.spec import ToolContext
from vagent.application.turn_service import kept_words, recorded_args
from vagent.domain.checkout import Address, CartOp, CheckoutView
from vagent.domain.commerce import CommerceError, ItemRef
from vagent.domain.page import CheckoutState, PageState
from vagent.domain.sessions import SessionMessage
from vagent.domain.ui_commands import CartUpdated, Navigate

pytestmark = pytest.mark.anyio

PHONE = "NB-PH-001"  # Galaxy S23 Ultra: storage 256 / 512 / 1024


def _catalog() -> CatalogService:
    """The demo catalog with shop ids on the phone (500; its storage options 501-503)."""
    products = []
    for p in CATALOG.catalog.products:
        if p.id == PHONE:
            variants = tuple(
                v.model_copy(update={"external_id": str(501 + i)}) for i, v in enumerate(p.variants)
            )
            p = p.model_copy(update={"external_id": "500", "variants": variants})
        products.append(p)
    return CatalogService(CATALOG.catalog.model_copy(update={"products": tuple(products)}))


def _item(key: str, pid: int, name: str, quantity: int, price: int) -> dict[str, Any]:
    return {
        "key": key,
        "id": pid,
        "name": name,
        "quantity": quantity,
        "variation": [],
        "prices": {"price": str(price * 100), "currency_minor_unit": 2},
        "totals": {"line_total": str(price * quantity * 100), "currency_minor_unit": 2},
        "images": [],
    }


class FakeShop:
    """The shop's cart, as the Store API answers it."""

    def __init__(self) -> None:
        self.items = [
            _item("k1", 501, "Samsung Galaxy S23 Ultra", 1, 4000),
            _item("k2", 9, "Sony WH-1000XM5", 1, 1200),
        ]
        self.refuse = False
        self.discount = 0
        self.address: dict[str, str] = {}

    def view(self) -> CheckoutView:
        total = sum(int(i["totals"]["line_total"]) for i in self.items)
        return checkout_view(
            {
                "items": self.items,
                "coupons": [],
                "totals": {
                    "total_items": str(total),
                    "total_discount": str(self.discount * 100),
                    "total_shipping": None,
                    "total_tax": "0",
                    "total_price": str(total - self.discount * 100),
                    "currency_code": "SAR",
                    "currency_minor_unit": 2,
                },
                "shipping_rates": [],
                "payment_methods": ["cod"],
                "shipping_address": self.address,
                "billing_address": self.address,
                "needs_shipping": True,
            }
        )

    async def checkout_view(self, handle: str) -> CheckoutView:
        return self.view()

    async def change_cart(
        self, handle: str, op: CartOp, value: str, quantity: int = 0
    ) -> CheckoutView:
        if self.refuse:
            raise CommerceError("rejected", "woocommerce_rest_cart_invalid_key")
        if op == "apply_coupon":
            if value != "SAVE10":
                raise CommerceError("rejected", "woocommerce_rest_cart_coupon_error")
            self.discount = 520
        for item in self.items:
            if item["key"] == value:
                if op == "remove":
                    self.items.remove(item)
                else:
                    price = int(item["prices"]["price"]) // 100
                    self.items[self.items.index(item)] = _item(
                        value, item["id"], item["name"], quantity, price
                    )
        return self.view()

    async def set_customer(self, handle: str, address: Address) -> CheckoutView:
        self.address = address.model_dump()
        return self.view()

    async def add_to_cart(self, handle: str, ref: ItemRef, quantity: int) -> None:
        name = "Samsung Galaxy S23 Ultra"
        self.items.append(_item("k3", int(ref.variation or ref.product), name, quantity, 4500))


def tools(
    shop: FakeShop,
    checkout: CheckoutService | None = None,
    orders: bool = True,
    said: str = "",
) -> TurnTools:
    ctx = ToolContext(
        checkout=checkout,
        orders=orders,
        site_id="demo-electronics",
        session=session(),
        lang="en",
        catalog=_catalog(),
        commerce=shop,  # type: ignore[arg-type]
        shop_cart="cart-token-1",
        message=said,
    )
    return ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)


async def test_make_it_three_by_name_and_remove_by_line_number() -> None:
    shop = FakeShop()
    t = tools(shop)
    reply = await call(t, "edit_cart", {"action": "set_quantity", "line": "galaxy", "quantity": 3})
    assert [ln["quantity"] for ln in reply["lines"]] == [3, 1] and reply["total"] == 13200
    reply = await call(t, "edit_cart", {"action": "remove", "line": "2"}, "c2")
    assert [ln["name"] for ln in reply["lines"]] == ["Samsung Galaxy S23 Ultra"]
    # A notice of the change, never the checkout or another widget mode.
    (notice,) = InteractionDispatcher(CATALOG, "SAR", None).on_events(t.executions[-1].events)
    assert notice == CartUpdated(action="remove", name="Sony WH-1000XM5", quantity=0)


async def test_swap_to_another_available_option_keeps_the_quantity() -> None:
    shop = FakeShop()
    reply = await call(
        tools(shop), "edit_cart", {"action": "swap_variant", "line": "1", "variant": "512"}
    )
    assert [i["id"] for i in shop.items] == [9, 502] and "error" not in reply


async def test_an_unclear_line_or_a_refused_edit_changes_nothing() -> None:
    shop = FakeShop()
    t = tools(shop)
    unclear = await call(t, "edit_cart", {"action": "remove", "line": "laptop"})
    assert unclear["error"] == "unknown_product" and len(shop.items) == 2
    assert "1. Samsung Galaxy S23 Ultra" in unclear["hint"]
    shop.refuse = True
    refused = await call(t, "edit_cart", {"action": "remove", "line": "sony"}, "c2")
    assert refused["error"] == "shop_unavailable" and len(shop.items) == 2
    bad = await call(t, "edit_cart", {"action": "set_quantity", "line": "1", "quantity": 0}, "c3")
    assert bad["error"] == "invalid_arguments"


async def test_a_spoken_discount_code_goes_to_the_shop_which_decides() -> None:
    shop = FakeShop()
    t = tools(shop)
    refused = await call(t, "edit_cart", {"action": "apply_coupon", "code": "FREE"})
    assert refused["error"] == "unknown_option" and shop.discount == 0
    missing = await call(t, "edit_cart", {"action": "apply_coupon"}, "c2")
    assert missing["error"] == "unknown_option"
    reply = await call(t, "edit_cart", {"action": "apply_coupon", "code": "SAVE10"}, "c3")
    assert (reply["discount"], reply["total"]) == (520, 4680)
    # A notice of the change, as after any other edit.
    (notice,) = InteractionDispatcher(CATALOG, "SAR", None).on_events(t.executions[-1].events)
    assert isinstance(notice, CartUpdated) and notice.action == "apply_coupon"


async def test_a_shop_whose_own_checkout_takes_the_order_has_no_order_tools() -> None:
    # checkout = "host": the shop's pages take the order, not a spoken yes. The
    # server, not a prompt rule, keeps the model from reviewing or placing one.
    t = tools(FakeShop(), orders=False)
    names = {d.name for d in t.declarations}
    assert "review_order" not in names and "confirm_order" not in names
    assert {"edit_cart", "get_cart"} <= names
    refused = await call(t, "confirm_order", {})
    assert refused["error"] == "unknown_tool", refused


async def test_a_review_in_the_turn_that_changed_the_cart_does_not_open_the_checkout() -> None:
    t = tools(FakeShop())
    await call(t, "edit_cart", {"action": "set_quantity", "line": "Sony WH-1000XM5", "quantity": 3})
    reply = await call(t, "review_order", {}, "c2")
    assert reply["total"] and "NOT opened" in reply["note"]
    assert t.executions[-1].events == ()  # no OrderReviewRequested: no checkout opens


async def test_review_reads_the_order_back_and_never_places_it() -> None:
    t = tools(FakeShop())
    reply = await call(t, "review_order", {})
    assert reply["placed"] is False and reply["total"] == 5200 and len(reply["lines"]) == 2
    (navigate,) = InteractionDispatcher(CATALOG, "SAR", None).on_events(t.executions[-1].events)
    assert navigate == Navigate(page="guided_checkout", step="review")


async def test_review_names_exactly_what_still_keeps_the_order_from_being_placed() -> None:
    shop, checkout = FakeShop(), CheckoutService()
    assert (await call(tools(shop, checkout), "review_order", {}))["missing"] == [
        "details",
        "payment",
    ]
    shop.address = {
        "first_name": "Sara", "last_name": "A", "email": "s@example.com", "phone": "0500000000",
        "address_1": "King Fahd Rd", "city": "Riyadh", "country": "SA",
    }  # fmt: skip
    # The store needs a postcode (Saudi addresses, WooCommerce's default): still details.
    assert (await call(tools(shop, checkout), "review_order", {}))["missing"] == [
        "details",
        "payment",
    ]
    shop.address["postcode"] = "12211"
    # Details and delivery done: only the payment is asked for, never the details again.
    assert (await call(tools(shop, checkout), "review_order", {}))["missing"] == ["payment"]
    checkout.note_payment("cart-token-1", "cod")
    ready = await call(tools(shop, checkout), "review_order", {})
    assert "missing" not in ready and ready["ask"]
    assert "5200" in ready["ask"]
    # Misheard and asked again: a short question, without the total.
    short = await call(tools(shop, checkout, said="deact"), "review_order", {})
    assert short["ask"] and not any(ch.isdigit() for ch in short["ask"])


async def test_a_misheard_answer_is_asked_about_shortly_without_the_order_again() -> None:
    """ "تمام. تاكد." and "deact" were each answered with the whole
    question and its total again."""
    shop, checkout = FakeShop(), CheckoutService()
    shop.address = {
        "first_name": "Sara", "last_name": "A", "email": "s@example.com", "phone": "0500000000",
        "address_1": "King Fahd Rd", "city": "Riyadh", "country": "SA", "postcode": "12211",
    }  # fmt: skip
    checkout.note_payment("cart-token-1", "cod")

    async def say(words: str, tool: str) -> dict[str, Any]:
        ctx = replace(tools(shop, checkout).context, message=words)
        return await call(ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB), tool, {})

    assert "5200" in (await say("finish my order", "review_order"))["ask"]
    first = await say("deact", "confirm_order")
    assert first["placed"] is False and first["reason"] == "misheard"
    assert "5200" not in first["ask"] and "Do not call review_order" in first["note"]
    # The model reviews all the same: still no total, and still the same open question.
    again = await say("deact", "review_order")
    assert again["ask"] == "Did you mean I should place the order?"
    second = await say("uh", "confirm_order")
    assert "press the button" in second["ask"]  # not the same words a third time


class OrderingShop(FakeShop):
    orders = 0

    async def place_order(self, handle: str, address: Any, payment_method: str) -> dict[str, Any]:
        self.orders += 1
        return {"order_id": "101"}


@pytest.mark.parametrize(
    ("between", "reply", "answer", "placed"),
    [
        ("deact", "Sorry, shall I place the order for 5200 SAR?", "yes", True),
        ("deact", "معذرة، ما فهمت. هل نأكد الطلب؟", "تمام. تاكد.", True),
        ("deact", "هل ترغب في تأكيد الطلب بإجمالي 5200 ريال؟", "تمام، أكيد", True),
        ("deact", "تبي تأكد عنوان الطلب؟", "تمام", False),
        ("deact", "نأكد الطلب، ولا تبي تعدل شي؟", "تمام", False),
        ("deact", "نأكد الطلب، ولا تبي تعدل شي؟", "تمام أكد", True),
        ("is delivery free?", "It is. Shall I place the order?", "yes, confirm the order", True),
        ("is delivery free?", "It is. Shall I place the order?", "yes", False),
        ("make it three", "Shall I place the order?", "yes, confirm the order", False),
        ("deact", "Do you want another colour?", "yes", False),  # another question
    ],
)
async def test_an_order_question_the_agent_repeats_by_itself_can_be_answered(
    between: str, reply: str, answer: str, placed: bool
) -> None:
    shop, checkout = OrderingShop(), CheckoutService()
    shop.address = {
        "first_name": "Sara", "last_name": "A", "email": "s@example.com", "phone": "0500000000",
        "address_1": "King Fahd Rd", "city": "Riyadh", "country": "SA", "postcode": "12211",
    }  # fmt: skip
    checkout.note_payment("cart-token-1", "cod")
    first = replace(tools(shop, checkout).context, message="finish my order")
    await call(ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(first, VOCAB), "review_order", {})
    now = datetime.now(UTC)
    said = [
        SessionMessage(role="user", content=between, at=now),
        SessionMessage(role="assistant", content=reply, at=now),
    ]
    ctx = replace(
        first, message=answer, session=first.session.model_copy(update={"messages": said})
    )
    t = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    assert (await call(t, "confirm_order", {}))["placed"] is placed
    assert shop.orders == int(placed)


# ---- the guided checkout, one step at a time ----------------------------

SAID = {
    "first_name": "Omar", "last_name": "Ali", "phone": "+966 50 000 0000", "email": "o@example.com",
    "city": "Riyadh", "address_1": "King Fahd Rd", "postcode": "12211",
}  # fmt: skip


class Walk:
    """A visitor going through the checkout; the page reports the step the agent last showed."""

    def __init__(self) -> None:
        self.shop, self.checkout, self.turn = FakeShop(), CheckoutService(), 0
        self.state = CheckoutState(open=False)
        self.last: Any = None

    async def says(self, said: str, *calls: tuple[str, dict[str, Any]]) -> dict[str, Any]:
        self.turn += 1
        at = datetime.now(UTC)
        messages = [SessionMessage(role="user", content="hi", at=at)] * self.turn
        ctx = tools(self.shop, self.checkout, said=said).context
        page = PageState(view="listing", route="/", checkout=self.state)
        now = ctx.session.model_copy(update={"page": page, "messages": messages})
        t = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(replace(ctx, session=now), VOCAB)
        reply: dict[str, Any] = {}
        for n, (name, args) in enumerate(calls):
            reply = await call(t, name, args, f"c{n}")
            for c in InteractionDispatcher(CATALOG, "SAR", page).on_events(t.executions[-1].events):
                self.last = c
                if step := getattr(c, "step", None):
                    self.state = CheckoutState(open=True, step=step)
        return reply


REVIEW: tuple[str, dict[str, Any]] = ("review_order", {})


async def test_the_checkout_opens_at_the_products_and_moves_one_step_for_each_answer() -> None:
    w = Walk()
    first = await w.says("finish my order", REVIEW, REVIEW)  # twice in a turn: still one step
    assert (first["step"], w.state.step) == ("cart", "cart") and len(first["lines"]) == 2
    details = await w.says("yes", REVIEW)
    assert details["step"] == "shipping" and "yourself" in details["ask"]
    assert "phone" in details["details_missing"]
    part = await w.says("you do it", ("fill_checkout", {"first_name": "Omar"}))
    assert "phone" in part["details_missing"] and w.shop.address == {}  # the shop: only when whole
    done = await w.says("...", ("fill_checkout", SAID), REVIEW)
    assert done["step"] == "shipping" and w.shop.address["phone"] == "+966500000000"
    assert "966500000000" not in str(done)  # the model never gets the values back
    pay = await w.says("yes", REVIEW)
    assert pay["step"] == "payment" and pay["ask"] == "How would you like to pay?"
    review = await w.says("cash", ("fill_checkout", {"payment": "cash_on_delivery"}), REVIEW)
    assert review["step"] == "review"
    assert "5200" in review["ask"] and "cash on delivery" in review["ask"]


async def test_a_yes_before_the_review_never_places_the_order() -> None:
    w = Walk()
    w.shop.address = {**SAID, "country": "SA"}
    w.checkout.note_payment("cart-token-1", "cod")  # nothing is missing: only the asking is
    await w.says("finish my order", REVIEW)
    for step in ("cart", "shipping"):
        assert w.state.step == step
        refused = await w.says("yes, confirm the order", ("confirm_order", {}))
        assert refused["placed"] is False and refused["reason"] == "no_question"
        assert w.state.step == step  # and it does not jump to the review either
        known = await w.says("yes", REVIEW)
    assert known["step"] == "review" and known["ask"]
    # Back at the products: the order question asked before is closed.
    w.state = CheckoutState(open=False)
    w.turn += 9
    assert (await w.says("finish", REVIEW))["step"] == "cart"
    assert (await w.says("yes", ("confirm_order", {})))["reason"] == "no_question"


async def test_known_details_are_only_confirmed_and_a_card_number_is_never_entered() -> None:
    w = Walk()
    w.shop.address = {**SAID, "country": "SA"}
    await w.says("finish my order", REVIEW)
    known = await w.says("yes", REVIEW)
    assert known["ask"].endswith("Are they right?") and "Omar" not in str(known)
    wrongs: list[dict[str, Any]] = [
        {"postcode": "4111 1111 1111 1"},
        {"address_1": "card 4111111111111111"},
        {"phone": "0500"},
        {"email": "omar at example"},
        {"payment": "tabby"},  # not offered by this shop
        {},
    ]
    for wrong in wrongs:
        assert "error" in await w.says("here", ("fill_checkout", wrong)), wrong
    w.shop.items.clear()  # an empty cart has nothing to order
    assert "error" in await w.says("here", ("fill_checkout", {"first_name": "Omar"}))


def test_details_told_to_the_agent_are_not_kept() -> None:
    gave = SimpleNamespace(name="fill_checkout", args={"phone": "0500000000", "payment": "mada"})
    paid = SimpleNamespace(name="fill_checkout", args={"payment": "mada"})
    assert "0500" not in kept_words("رقمي 0500000000", [gave])  # type: ignore[list-item]
    assert kept_words("mada", [paid]) == "mada"  # type: ignore[list-item]
    assert recorded_args(gave.args) == {"payment": "mada"}
