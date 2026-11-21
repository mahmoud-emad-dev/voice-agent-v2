"""CommercePort: the fixture adapter and the WooCommerce adapter mean the same things.

The contract runs on three worlds: the fixture adapter, the WooCommerce adapter against the
fake store (tests/fake_woo.py, the Store API shapes of WooCommerce 11.3), and, when
VAGENT_TEST_WOO_BASE_URL, VAGENT_TEST_WOO_HOME_URL and VAGENT_TEST_WOO_SECRETS (a folder
with rest-read-consumer-key and rest-read-consumer-secret) are set, the hosted test store.
WooCommerce-only behaviour (retries, timeouts, unknown outcomes) runs on the fake store.
"""

import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx2
import pytest

from tests.fake_woo import FakeWooStore
from vagent.adapters.outbound.commerce.fixture import FixtureCommerce, ref_of
from vagent.adapters.outbound.commerce.woocommerce import WooClient, WooCommerce, WooConnection
from vagent.application.ports import CommercePort
from vagent.bootstrap import load_catalogs, load_sites
from vagent.domain.commerce import (
    CommerceError,
    EffectOutcomeUnknown,
    ItemRef,
    OrderItem,
    OrderProof,
    OrderView,
)

pytestmark = pytest.mark.anyio

CATALOG = load_catalogs(load_sites())["demo-electronics"].catalog
LIVE = {k: os.environ.get(f"VAGENT_TEST_WOO_{k}") for k in ("BASE_URL", "HOME_URL", "SECRETS")}


@dataclass
class Items:
    """The same kinds of item in each world, by SKU."""

    simple: str  # in stock, at least 2 left
    simple_price: float
    out_of_stock: str
    variable: str  # a product with variations (not buyable without choosing one)
    variant: str  # one of its variations, in stock
    variant_price: float
    variant_out_of_stock: str


FIXTURE_ITEMS = Items(
    "NB-PH-007", 2899, "NB-EB-004", "NB-PH-008", "NB-PH-008-BLACK-256", 3949, "NB-PH-008-BLACK-512"
)
STORE_ITEMS = Items(
    "AUD-EB-LITE", 799, "AUD-EB-SPORT", "CLO-TEE", "CLO-TEE-BLACK-M", 350, "CLO-TEE-WHITE-XL"
)
PROOF = OrderProof(order_id=53, order_key="wc_order_Abc123xyz", email="shopper@example.com")
ORDER = OrderView(
    order_id=53,
    status="processing",
    items=(OrderItem(name="Mug", quantity=1),),
    total=150,
    currency="SAR",
)


@dataclass
class World:
    port: CommercePort
    items: Items
    refs: dict[str, ItemRef]  # SKU -> ref
    orders: bool  # whether the world holds the test order PROOF


def _fixture_refs() -> dict[str, ItemRef]:
    refs = {}
    for product in CATALOG.products:
        refs[product.id] = ref_of(product)
        for variant in product.variants:
            refs[variant.sku] = ref_of(product, variant)
    return refs


def _fake_refs(store: FakeWooStore) -> dict[str, ItemRef]:
    refs = {}
    for item in store.items.values():
        if item.parent:
            refs[item.sku] = ItemRef(product=str(item.parent), variation=str(item.id))
        else:
            refs[item.sku] = ItemRef(product=str(item.id))
    return refs


async def _live_refs(client: WooClient) -> dict[str, ItemRef]:
    refs = {}
    response = await client.rest("/products", {"per_page": "100"})
    for product in response.json():
        refs[product["sku"]] = ItemRef(product=str(product["id"]))
        if product["type"] == "variable":
            found = await client.rest(f"/products/{product['id']}/variations", {"per_page": "100"})
            for v in found.json():
                refs[v["sku"]] = ItemRef(product=str(product["id"]), variation=str(v["id"]))
    return refs


def fake_woo(store: FakeWooStore, retries: int = 2) -> WooCommerce:
    connection = WooConnection(
        base_url="http://10.0.0.9",
        home_url="https://shop.example",
        consumer_key="ck_test",
        consumer_secret="cs_test",
        retries=retries,
    )
    return WooCommerce(WooClient(connection, transport=store.transport()))


@pytest.fixture(params=["fixture", "woocommerce", "hosted"])
async def world(request: pytest.FixtureRequest) -> AsyncIterator[World]:
    if request.param == "fixture":
        yield World(
            FixtureCommerce(CATALOG, [(PROOF, ORDER)]), FIXTURE_ITEMS, _fixture_refs(), True
        )
    elif request.param == "woocommerce":
        store = FakeWooStore(CATALOG)
        store.add_order(53, PROOF.order_key, PROOF.email, "Mug", 1)
        port = fake_woo(store)
        yield World(port, FIXTURE_ITEMS, _fake_refs(store), True)
        await port.aclose()
    else:
        if not all(LIVE.values()):
            pytest.skip("VAGENT_TEST_WOO_* not set: no hosted test store")
        secrets = Path(str(LIVE["SECRETS"]))
        client = WooClient(
            WooConnection(
                base_url=str(LIVE["BASE_URL"]),
                home_url=str(LIVE["HOME_URL"]),
                consumer_key=(secrets / "rest-read-consumer-key").read_text().strip(),
                consumer_secret=(secrets / "rest-read-consumer-secret").read_text().strip(),
            )
        )
        port = WooCommerce(client)
        yield World(port, STORE_ITEMS, await _live_refs(client), False)
        await port.aclose()


# ---- the shared contract ------------------------------------------------------------------


async def test_live_offers_are_the_shops_current_terms(world: World) -> None:
    i, refs = world.items, world.refs
    unknown = ItemRef(product="999999")
    wrong_parent = ItemRef(product=refs[i.simple].product, variation=refs[i.variant].variation)

    offers = await world.port.live_offers(
        [
            *(refs[i.simple], refs[i.variant], refs[i.variant_out_of_stock], refs[i.variable]),
            *(unknown, wrong_parent),
        ]
    )

    assert offers[refs[i.simple]].price == i.simple_price
    assert offers[refs[i.simple]].available
    assert offers[refs[i.variant]].price == i.variant_price
    assert not offers[refs[i.variant_out_of_stock]].available
    assert unknown not in offers  # not sold: absent, not an error
    assert wrong_parent not in offers  # a variation is only ever its own product's
    # A product with variations is not sold as itself: no one price or stock for all options.
    assert refs[i.variable] not in offers


async def test_a_confirmed_line_lands_in_the_shoppers_cart(world: World) -> None:
    i, refs = world.items, world.refs
    cart = await world.port.read_cart(None)
    assert cart.count == 0 and cart.handle

    after = await world.port.add_to_cart(cart.handle, refs[i.simple], 2)

    assert after.quantity_of(refs[i.simple]) == 2
    assert next(x for x in after.lines if x.ref == refs[i.simple]).unit_price == i.simple_price
    again = await world.port.read_cart(cart.handle)  # the first handle still names it
    assert again.quantity_of(refs[i.simple]) == 2 and again.continued
    # Handles may be re-issued (Woo: each second); the cart's identity does not change.
    assert again.cart_id == after.cart_id == cart.cart_id
    variant = await world.port.add_to_cart(after.handle, refs[i.variant], 1)
    assert variant.quantity_of(refs[i.variant]) == 1  # a variation keeps its own identity


async def test_an_unknown_cart_token_is_refused_never_a_new_cart(world: World) -> None:
    # WooCommerce answers a write with an unknown Cart-Token with 401 (missing nonce) and a new
    # empty cart's token: the shopper's cart is gone, and nothing may land in one they never
    # see. Reading with it gives a new cart with a new handle (the caller compares handles).
    i, refs = world.items, world.refs

    with pytest.raises(CommerceError) as refused:
        await world.port.add_to_cart("no-such-cart-token", refs[i.simple], 1)
    fresh = await world.port.read_cart("no-such-cart-token")

    assert (refused.value.kind, refused.value.detail) == ("rejected", "cart_expired")
    assert fresh.handle != "no-such-cart-token" and fresh.count == 0


async def test_the_shop_refuses_what_it_cannot_sell(world: World) -> None:
    i, refs = world.items, world.refs
    handle = (await world.port.read_cart(None)).handle

    for ref, kind in (
        (refs[i.out_of_stock], "out_of_stock"),
        (refs[i.variant_out_of_stock], "out_of_stock"),
        (refs[i.variable], "invalid_item"),  # a variation must be chosen
        (ItemRef(product="999999"), "invalid_item"),
    ):
        with pytest.raises(CommerceError) as refused:
            await world.port.add_to_cart(handle, ref, 1)
        assert refused.value.kind == kind
    with pytest.raises(CommerceError) as too_many:
        await world.port.add_to_cart(handle, refs[i.simple], 10_000)
    assert too_many.value.kind == "out_of_stock"
    assert (await world.port.read_cart(handle)).count == 0  # nothing was added


async def test_an_order_is_read_only_with_its_own_proof(world: World) -> None:
    if not world.orders:
        pytest.skip("hosted orders have their own test, with proofs read from the store")

    assert await world.port.order(PROOF) == ORDER
    for wrong in (
        PROOF.model_copy(update={"email": "someone@example.com"}),
        PROOF.model_copy(update={"order_key": "wc_order_Zzz999zzz"}),
        PROOF.model_copy(update={"order_id": 54}),
    ):
        assert await world.port.order(wrong) is None  # all alike: nothing to enumerate


async def test_the_hosted_stores_orders_are_read_only_with_their_own_proof() -> None:
    # Two test orders (53 processing, 54 completed; cash on delivery, never paid). Their proof
    # is read here as an operator would, with the store's read key; the shopper-facing path
    # under test is the Store API order endpoint with that proof alone.
    if not all(LIVE.values()):
        pytest.skip("VAGENT_TEST_WOO_* not set: no hosted test store")
    secrets = Path(str(LIVE["SECRETS"]))
    client = WooClient(
        WooConnection(
            base_url=str(LIVE["BASE_URL"]),
            home_url=str(LIVE["HOME_URL"]),
            consumer_key=(secrets / "rest-read-consumer-key").read_text().strip(),
            consumer_secret=(secrets / "rest-read-consumer-secret").read_text().strip(),
        )
    )
    port = WooCommerce(client)
    proofs = []
    for order_id in (53, 54):
        data = (await client.rest(f"/orders/{order_id}", {})).json()
        proofs.append(
            OrderProof(
                order_id=order_id, order_key=data["order_key"], email=data["billing"]["email"]
            )
        )
    a, b = proofs

    own = await port.order(a)
    wrong = [
        await port.order(a.model_copy(update={"email": "someone@example.com"})),
        await port.order(a.model_copy(update={"order_key": "wc_order_Zzz999zzz"})),
        await port.order(a.model_copy(update={"order_key": b.order_key})),  # another's key
        await port.order(b.model_copy(update={"email": a.email})),  # another's email
        await port.order(a.model_copy(update={"order_id": 999999})),
    ]
    await port.aclose()

    assert own is not None and own.order_id == 53 and own.items
    assert "address" not in own.model_dump_json()  # the view carries no contact details
    assert wrong == [None] * 5  # all alike: nothing to tell one order from another


# ---- WooCommerce transport behaviour ----------------------------------------------------------


@pytest.fixture
def store() -> FakeWooStore:
    return FakeWooStore(CATALOG)


@pytest.mark.parametrize("fault", ["timeout_after_apply", "garbled_after_apply"])
async def test_an_add_the_store_applied_without_a_readable_answer_is_an_unknown_outcome(
    store: FakeWooStore, fault: str
) -> None:
    woo = fake_woo(store)
    ref = _fake_refs(store)["NB-PH-007"]
    handle = (await woo.read_cart(None)).handle
    store.fault = fault  # type: ignore[assignment]

    with pytest.raises(EffectOutcomeUnknown):
        await woo.add_to_cart(handle, ref, 1)

    assert store.requests.count("POST /cart/add-item") == 1  # never resent
    assert (await woo.read_cart(handle)).quantity_of(ref) == 1  # reading back tells the truth


@pytest.mark.parametrize("fault", ["timeout_before_apply", "server_error"])
async def test_an_effect_without_an_answer_is_unknown_and_never_retried(
    store: FakeWooStore, fault: str
) -> None:
    woo = fake_woo(store)
    ref = _fake_refs(store)["NB-PH-007"]
    handle = (await woo.read_cart(None)).handle
    store.fault = fault  # type: ignore[assignment]

    with pytest.raises(EffectOutcomeUnknown):
        await woo.add_to_cart(handle, ref, 1)

    assert store.requests.count("POST /cart/add-item") == 1


@pytest.mark.parametrize(
    "item",
    [
        # a variation this process has not seen, and the product read that resolves it fails
        {"id": 77, "key": "k", "type": "variation", "quantity": 1, "prices": {}},
        "not an object",
        {"id": 78, "key": "k", "quantity": 1, "variation": ["not an object"]},
    ],
)
async def test_an_applied_add_whose_cart_cannot_be_read_is_never_a_refusal(item: Any) -> None:
    # Woo added the line (201), but its reply cannot be read: a refusal here would free the
    # offer and the next click would add the line again.
    adds = []

    def store(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            adds.append(request)
            return httpx2.Response(201, headers={"Cart-Token": "tok"}, json={"items": [item]})
        return httpx2.Response(503)  # GET /products/77

    connection = WooConnection(
        base_url="http://10.0.0.9", home_url="https://shop.example", consumer_key="k",
        consumer_secret="s", retries=0,
    )  # fmt: skip
    woo = WooCommerce(WooClient(connection, transport=httpx2.MockTransport(store)))

    with pytest.raises(EffectOutcomeUnknown):
        await woo.add_to_cart("tok", ItemRef(product="5"), 1)
    assert len(adds) == 1


async def test_an_effect_that_never_reached_the_store_is_a_plain_failure() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    connection = WooConnection(
        base_url="http://10.0.0.9", home_url="https://shop.example", consumer_key="k",
        consumer_secret="s",
    )  # fmt: skip
    woo = WooCommerce(WooClient(connection, transport=httpx2.MockTransport(refuse)))

    with pytest.raises(CommerceError) as failed:
        await woo.add_to_cart("token", ItemRef(product="1000"), 1)
    assert failed.value.kind == "unavailable"  # not sent: nothing can have happened


async def test_reads_retry_a_passing_failure_within_their_budget(store: FakeWooStore) -> None:
    failures = [503, 429]

    def flaky(request: httpx2.Request) -> httpx2.Response:
        if failures:
            return httpx2.Response(failures.pop(0), headers={"Retry-After": "0"})
        return store.handle(request)

    connection = WooConnection(
        base_url="http://10.0.0.9", home_url="https://shop.example", consumer_key="k",
        consumer_secret="s",
    )  # fmt: skip
    woo = WooCommerce(WooClient(connection, transport=httpx2.MockTransport(flaky)), live_retries=2)
    ref = _fake_refs(store)["NB-PH-007"]

    offers = await woo.live_offers([ref])

    assert offers[ref].price == 2899


async def test_reads_give_up_after_their_retries(store: FakeWooStore) -> None:
    def down(request: httpx2.Request) -> httpx2.Response:
        store.requests.append(request.url.path)
        return httpx2.Response(503)

    connection = WooConnection(
        base_url="http://10.0.0.9", home_url="https://shop.example", consumer_key="k",
        consumer_secret="s",
    )  # fmt: skip
    woo = WooCommerce(WooClient(connection, transport=httpx2.MockTransport(down)), live_retries=1)

    with pytest.raises(CommerceError) as failed:
        await woo.live_offers([ItemRef(product="1000")])
    assert failed.value.kind == "unavailable"
    assert len(store.requests) == 2  # one try and one retry


async def test_an_expired_cart_token_starts_a_new_cart(store: FakeWooStore) -> None:
    woo = fake_woo(store)

    cart = await woo.read_cart("expired-token")

    assert cart.handle != "expired-token" and cart.count == 0


async def test_rest_reads_over_plain_http_are_signed_not_sent_with_the_secret() -> None:
    seen: list[httpx2.Request] = []

    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=[])

    connection = WooConnection(
        base_url="http://10.0.0.9",
        home_url="https://shop.example",
        consumer_key="ck_test",
        consumer_secret="cs_never_on_the_wire",
    )
    client = WooClient(connection, transport=httpx2.MockTransport(record))

    await client.rest("/products", {"per_page": "100"})

    request = seen[0]
    assert "cs_never_on_the_wire" not in str(request.url)
    assert "authorization" not in request.headers
    assert request.url.params["oauth_signature_method"] == "HMAC-SHA256"
    assert request.headers["host"] == "shop.example"  # WordPress answers for its home host
