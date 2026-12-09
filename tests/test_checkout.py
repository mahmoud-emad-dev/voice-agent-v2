"""The guided checkout: an order only for the revision the visitor confirmed, at most once."""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest

from vagent.adapters.outbound.commerce.woocommerce import (
    WooClient,
    WooCommerce,
    WooConnection,
    checkout_view,
    postcode_required,
)
from vagent.application.checkout import CheckoutService, InMemoryOrderClaims, PlaceResult
from vagent.domain.checkout import Address, CartOp, CheckoutView, PlacedOrder, cart_id
from vagent.domain.commerce import CommerceError, EffectOutcomeUnknown
from vagent.domain.sessions import Scope

pytestmark = pytest.mark.anyio

SCOPE = Scope(tenant_id="t1", site_id="kitra")

ADDRESS = Address(
    first_name="Sara",
    last_name="Ali",
    email="sara@example.com",
    phone="0500000000",
    address_1="King Fahd Rd 1",
    city="Riyadh",
    postcode="12211",
)


def store_cart(quantity: int = 2, price: str = "450", coupon: bool = False) -> dict[str, Any]:
    total = int(price) * quantity - (50 if coupon else 0)
    return {
        "items": [
            {
                "key": "k1",
                "id": 7,
                "name": "Sony WH-1000XM5 &amp; case",
                "quantity": quantity,
                "variation": [{"attribute": "Color", "value": "Black"}],
                "prices": {"price": price},
                "totals": {"line_total": str(int(price) * quantity)},
                "images": [{"thumbnail": "https://shop.example/t.jpg"}],
            }
        ],
        "coupons": [{"code": "SAVE50", "totals": {"total_discount": "50"}}] if coupon else [],
        "totals": {
            "total_items": str(int(price) * quantity),
            "total_discount": "50" if coupon else "0",
            "total_shipping": "25",
            "total_tax": "0",
            "total_price": str(total + 25),
            "currency_code": "SAR",
            "currency_minor_unit": 0,
        },
        "shipping_rates": [
            {
                "package_id": 0,
                "shipping_rates": [
                    {
                        "rate_id": "flat_rate:1",
                        "name": "Standard",
                        "price": "25",
                        "selected": True,
                        "delivery_time": "2&ndash;4 days",
                    }
                ],
            }
        ],
        "payment_methods": ["cod", "cheque"],
        "billing_address": ADDRESS.model_dump(),
        "needs_shipping": True,
    }


class FakeShop:
    def __init__(self) -> None:
        self.cart = store_cart()
        self.orders = 0
        self.fail: Exception | None = None
        self.gate: asyncio.Event | None = None

    async def checkout_view(self, handle: str) -> CheckoutView:
        return checkout_view(self.cart)

    async def change_cart(
        self, handle: str, op: CartOp, value: str, quantity: int = 0
    ) -> CheckoutView:
        if op == "apply_coupon" and value != "SAVE50":
            raise CommerceError("rejected", "woocommerce_rest_cart_coupon_error")
        q = quantity if op == "set_quantity" else self.cart["items"][0]["quantity"]
        self.cart = store_cart(q, coupon=op == "apply_coupon")
        return checkout_view(self.cart)

    async def set_customer(self, handle: str, address: Address) -> CheckoutView:
        return checkout_view(self.cart)

    async def select_rate(self, handle: str, package_id: int, rate_id: str) -> CheckoutView:
        return checkout_view(self.cart)

    async def place_order(
        self, handle: str, address: Address, payment_method: str
    ) -> dict[str, Any]:
        if self.gate:
            await self.gate.wait()
        if self.fail:
            raise self.fail
        self.orders += 1
        return {
            "order_id": str(100 + self.orders),
            "status": "processing",
            "total": 925.0,
            "currency": "SAR",
        }


async def place(
    service: CheckoutService, shop: FakeShop, revision: str, key: str = "key-00000001"
) -> PlaceResult:
    return await service.place(
        shop,
        "cart-token",
        scope=SCOPE,
        revision=revision,
        idempotency_key=key,
        payment_method="cod",
        address=ADDRESS,
    )


def test_store_cart_is_read_in_major_units_and_unescaped() -> None:
    view = checkout_view(store_cart(coupon=True))
    assert view.lines[0].name == "Sony WH-1000XM5 & case"
    assert view.lines[0].options == {"Color": "Black"}
    assert (view.totals.discount, view.totals.total, view.coupons[0].code) == (50, 875, "SAVE50")
    assert view.shipping_rates[0].selected and view.payment_methods == ("cod", "cheque")
    # The shop's own delivery time is passed on as written; no description: empty.
    assert (view.shipping_rates[0].delivery_time, view.shipping_rates[0].description) == (
        "2\u20134 days",
        "",
    )


async def test_confirmed_revision_places_one_order_even_when_repeated() -> None:
    shop, service = FakeShop(), CheckoutService()
    revision = checkout_view(shop.cart).revision("cod")
    first = await place(service, shop, revision)
    again = await place(service, shop, revision)
    assert first.status == again.status == "placed"
    assert first.order and again.order and first.order.order_id == again.order.order_id
    assert shop.orders == 1


async def test_a_change_after_review_makes_the_confirmation_stale() -> None:
    shop, service = FakeShop(), CheckoutService()
    revision = checkout_view(shop.cart).revision("cod")
    await service.change(shop, "cart-token", "set_quantity", "k1", 3)
    stale = await place(service, shop, revision)
    assert stale.status == "stale" and shop.orders == 0 and stale.revision != revision
    assert checkout_view(shop.cart).revision("cheque") != checkout_view(shop.cart).revision("cod")


async def test_concurrent_confirmations_send_one_order() -> None:
    shop, service = FakeShop(), CheckoutService()
    shop.gate = asyncio.Event()
    revision = checkout_view(shop.cart).revision("cod")
    first = asyncio.create_task(place(service, shop, revision, "key-00000001"))
    await asyncio.sleep(0)
    other = await place(service, shop, revision, "key-00000002")
    shop.gate.set()
    assert other.status == "in_progress" and (await first).status == "placed" and shop.orders == 1


async def test_refusal_frees_the_key_but_an_unknown_outcome_never_resends() -> None:
    shop, service = FakeShop(), CheckoutService()
    revision = checkout_view(shop.cart).revision("cod")
    shop.fail = CommerceError("rejected", "woocommerce_rest_out_of_stock")
    assert (await place(service, shop, revision)).status == "refused"
    shop.fail = None
    assert (await place(service, shop, revision)).status == "placed"
    shop2, service2 = FakeShop(), CheckoutService()
    shop2.fail = EffectOutcomeUnknown("timeout")
    assert (await place(service2, shop2, revision)).status == "unknown"
    shop2.fail = None
    assert (await place(service2, shop2, revision)).status == "unknown" and shop2.orders == 0


async def test_incomplete_details_or_unoffered_payment_place_nothing() -> None:
    shop, service = FakeShop(), CheckoutService()
    revision = checkout_view(shop.cart).revision("card")
    result = await service.place(
        shop,
        "t",
        scope=SCOPE,
        revision=revision,
        idempotency_key="key-00000001",
        payment_method="card",
        address=ADDRESS,
    )
    assert result.status == "incomplete" and shop.orders == 0


async def test_cart_edits_validate_quantity_and_report_invalid_coupons() -> None:
    shop, service = FakeShop(), CheckoutService()
    with pytest.raises(CommerceError):
        await service.change(shop, "t", "set_quantity", "k1", 0)
    with pytest.raises(CommerceError):
        await service.change(shop, "t", "apply_coupon", "BOGUS", 0)
    view = await service.change(shop, "t", "apply_coupon", "SAVE50", 0)
    assert view.totals.discount == 50


async def test_claims_outlive_a_restart_and_a_cut_off_send_never_resends() -> None:
    shop, claims = FakeShop(), InMemoryOrderClaims()  # the durable store, shared by both
    revision = checkout_view(shop.cart).revision("cod")
    assert (await place(CheckoutService(claims), shop, revision)).status == "placed"
    restarted = CheckoutService(claims)
    assert (await place(restarted, shop, revision)).status == "placed" and shop.orders == 1
    # A send cut off by a restart left a pending claim: its key answers "unknown" ...

    cart = hashlib.sha256(cart_id("cart-token").encode()).hexdigest()[:16]
    old = datetime.now(UTC) - timedelta(minutes=5)
    cut = PlacedOrder(idempotency_key="key-cut-0001", revision=revision, status="pending", at=old)
    await claims.put(SCOPE, cart, cut)
    assert (await place(restarted, shop, revision, "key-cut-0001")).status == "unknown"
    # ... and, once settled, no longer blocks a new confirmation (revalidated as usual).
    assert (await place(restarted, shop, revision, "key-new-0001")).status == "placed"
    assert shop.orders == 2


def test_the_cart_token_travels_in_the_body_so_a_proxy_cannot_drop_it(tmp_path: Any) -> None:
    # A proxy forwarded only an allow-list of headers: the old X-Shop-Cart header never
    # arrived, every read failed and the checkout showed no items, only "that did not work".
    from fastapi.testclient import TestClient

    from tests.conftest import Visitor
    from vagent.adapters.outbound.llm.fake import FakeTextModel
    from vagent.config import Settings
    from vagent.main import create_app

    settings = Settings(_env_file=None, observability={"turn_ledger_path": tmp_path / "t.jsonl"})
    with TestClient(create_app(settings, FakeTextModel())) as client:
        shops = client.app.state.commerce  # type: ignore[attr-defined]
        shops["demo-electronics"] = FakeShop()
        visitor = Visitor(client, "demo-electronics")
        read = visitor.post("/api/v1/checkout/view", json={"shop_cart": "cart-token-1"})
        missing = visitor.post("/api/v1/checkout/view", json={})
        edit = visitor.post(
            "/api/v1/checkout/cart",
            json={"shop_cart": "cart-token-1", "op": "set_quantity", "value": "k1", "quantity": 3},
        )
        del shops["demo-electronics"]  # not a real shop: nothing to close at shutdown
    assert read.status_code == 200, read.text
    assert [line["quantity"] for line in read.json()["view"]["lines"]] == [2]
    assert missing.status_code == 422
    assert edit.status_code == 200 and edit.json()["view"]["lines"][0]["quantity"] == 3


def test_the_postcode_follows_the_stores_own_address_rules() -> None:
    rules = {
        "default": {"postcode": {"required": True}},
        "AE": {"postcode": {"required": False, "hidden": True}},
        "BH": {"postcode": {"required": False}},
    }
    assert postcode_required(rules, "SA")  # the default: WooCommerce's Saudi rule
    assert not postcode_required(rules, "AE") and not postcode_required(rules, "BH")
    assert postcode_required({"SA": {"postcode": {"required": False}}}, "EG")
    assert not postcode_required({"SA": {"postcode": {"required": False}}}, "SA")
    assert postcode_required(None, "SA")  # unreadable: ask for it rather than be refused


async def test_the_checkout_view_says_whether_the_store_needs_a_postcode() -> None:
    # The checkout hid the postcode, the store required it, the order was
    # refused. The rules are read from the store's own page, once, not per cart.
    import json

    locale = json.dumps({"SA": {"postcode": {"required": False}}})
    page = f"<script>var wc_address_i18n_params = {json.dumps({'locale': locale})};\n</script>"
    pages = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/cart/":
            pages.append(1)
            return httpx2.Response(200, text=page)
        return httpx2.Response(200, json=store_cart())

    connection = WooConnection("https://shop.test", "https://shop.test", "ck", "cs")
    shop = WooCommerce(WooClient(connection, transport=httpx2.MockTransport(handle)))
    first, again = await shop.checkout_view("t"), await shop.checkout_view("t")
    assert first.needs_postcode is False and again.needs_postcode is False and pages == [1]
    address = ADDRESS.model_copy(update={"postcode": ""})
    assert first.takes(address) and not checkout_view(store_cart()).takes(address)


def test_a_line_carries_the_shops_own_code_so_its_picture_can_be_found() -> None:
    cart = {
        "items": [
            {"key": "a", "id": 1895, "sku": "KT-220", "quantity": 1},
            {"key": "b", "id": 7, "sku": "", "quantity": 1},
        ]
    }
    assert [line.sku for line in checkout_view(cart).lines] == ["KT-220", None]


class SignedInShop(FakeShop):
    """A signed-in customer's cart: it takes an address and has none at the next read."""

    async def checkout_view(self, handle: str) -> CheckoutView:
        return (await super().checkout_view(handle)).model_copy(update={"address": Address()})


async def test_a_signed_in_customers_details_are_kept_until_the_order_is_placed() -> None:
    service, shop = CheckoutService(), SignedInShop()
    assert not (await service.view(shop, "cart-token")).address.complete
    await service.set_address(shop, "cart-token", ADDRESS)

    view = await service.view(shop, "cart-token")
    assert view.address == ADDRESS
    assert (await service.view(shop, "another-cart")).address == Address()
    service.note_payment("cart-token", "cod")
    assert service.read_out("cart-token", view, "review it") is not None  # spoken orders too

    placed = await place(service, shop, view.revision("cod"))
    assert placed.status == "placed" and shop.orders == 1
    assert (await service.view(shop, "cart-token")).address == Address()


async def test_kept_details_run_out(monkeypatch: pytest.MonkeyPatch) -> None:
    service, shop = CheckoutService(), SignedInShop()
    await service.set_address(shop, "cart-token", ADDRESS)
    monkeypatch.setattr("vagent.application.checkout.ADDRESS_KEPT", timedelta(0))
    assert (await service.view(shop, "cart-token")).address == Address()
