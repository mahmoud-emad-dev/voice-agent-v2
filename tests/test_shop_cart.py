"""A confirmed offer lands in the shopper's own cart in the shop, once.

The shop is the fake WooCommerce store through the real adapter, so timeouts happen where
they happen in production: before the store applied the add, or after. The site's catalog
is its synchronized copy (the store's ids). The browser's cart is the one the storefront
gave it: the test reads it first, as the widget does, and sends its token with each click.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from tests.fake_woo import FakeWooStore
from tests.test_commerce import fake_woo
from vagent.adapters.outbound.commerce.woocommerce import WooCommerce
from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.cart import SETTLE, CartService
from vagent.application.services.catalog import CatalogError, CatalogService
from vagent.bootstrap import load_catalogs, load_sites
from vagent.domain.catalog import Catalog
from vagent.domain.commerce import ItemRef
from vagent.domain.sessions import Scope, SessionKey

pytestmark = pytest.mark.anyio

SHOP = load_catalogs(load_sites())["demo-electronics"].catalog
SCOPE = Scope(tenant_id="demo", site_id="demo-electronics", visitor_id=None)
PHONE, VARIANT = "NB-PH-007", "NB-PH-001-LAVENDER-256"  # a simple product; a variation


def synced(store: FakeWooStore) -> Catalog:
    """The site's copy of the store's catalog, with the store's ids."""
    products = [
        p.model_copy(
            update={
                "external_id": str(store.id_of(p.id)),
                "variants": [
                    v.model_copy(update={"external_id": str(store.id_of(v.sku))})
                    for v in p.variants
                ],
            }
        )
        for p in SHOP.products
    ]
    return SHOP.model_copy(update={"products": products})


class World:
    def __init__(self) -> None:
        self.store = FakeWooStore(SHOP)
        self.shop: WooCommerce = fake_woo(self.store)
        self.catalog = CatalogService(synced(self.store))
        self.sessions = InMemorySessionStore(idle_ttl_s=600, max_sessions=10)
        self.now = datetime(2026, 11, 10, 20, 0, tzinfo=UTC)
        self.cart = CartService(self.sessions, clock=lambda: self.now)
        self.key: SessionKey
        self.token: str

    async def start(self) -> World:
        self.key = (await self.sessions.create(SCOPE)).key
        self.token = (await self.shop.read_cart(None)).handle  # the storefront's cart
        return self

    async def offer(self, product: str, quantity: int = 1, variant: str | None = None) -> str:
        proposal = await self.cart.propose(
            self.catalog, self.key, product, quantity, variant, self.shop
        )
        return proposal.proposal_id

    async def click(self, proposal: str, key: str = "click-0001", token: str | None = "") -> str:
        done = await self.cart.confirm(
            self.catalog, self.key, proposal, key, self.shop, self.token if token == "" else token
        )
        return done.status

    async def in_cart(self, sku: str) -> int:
        item = self.store.items[self.store.id_of(sku)]
        ref = ItemRef(
            product=str(item.parent or item.id), variation=str(item.id) if item.parent else None
        )
        return (await self.shop.read_cart(self.token)).quantity_of(ref)

    def adds(self) -> int:
        return self.store.requests.count("POST /cart/add-item")


async def world() -> World:
    return await World().start()


async def test_a_simple_product_and_a_variation_land_in_the_shoppers_cart() -> None:
    w = await world()

    simple = await w.click(await w.offer(PHONE, 2))
    variation = await w.click(await w.offer("NB-PH-001", 1, "256"), key="click-0002")

    assert (simple, variation) == ("added", "added")
    assert (await w.in_cart(PHONE), await w.in_cart(VARIANT)) == (2, 1)
    session = await w.sessions.get(w.key.scope, w.key.session_id)
    assert session is not None and session.cart.count == 3  # the copy the widget shows


async def test_the_cart_the_shopper_already_has_is_the_one_that_grows() -> None:
    w = await world()
    await w.shop.add_to_cart(w.token, ItemRef(product=str(w.store.id_of(PHONE))), 1)  # storefront

    await w.click(await w.offer(PHONE))

    assert await w.in_cart(PHONE) == 2


async def test_an_option_the_product_does_not_have_is_never_offered() -> None:
    w = await world()

    with pytest.raises(CatalogError) as refused:
        await w.offer("NB-PH-001", 1, "4096")

    assert refused.value.code == "unknown_option"


@pytest.mark.parametrize(
    ("terms", "detail"),
    [
        ({"price": 4111}, "price changed"),
        ({"stock_status": "outofstock"}, "out_of_stock"),
        ({"stock_quantity": 1}, "not_enough_stock"),
    ],
)
async def test_a_change_in_the_shop_after_the_offer_adds_nothing(
    terms: dict[str, object], detail: str
) -> None:
    w = await world()
    offer = await w.offer("NB-PH-001", 2, "256")
    w.store.set_terms(VARIANT, **terms)

    done = await w.cart.confirm(w.catalog, w.key, offer, "click-0001", w.shop, w.token)

    assert (done.status, done.detail) == ("changed", detail)
    assert w.adds() == 0 and await w.in_cart(VARIANT) == 0


async def test_repeated_and_concurrent_clicks_add_once() -> None:
    w = await world()
    offer = await w.offer(PHONE)

    together = await asyncio.gather(*(w.click(offer, key=f"click-000{n}") for n in range(3)))
    again = await w.click(offer, key="click-0009")

    assert sorted(together)[0] == "added" and again == "already_added"
    assert w.adds() == 1 and await w.in_cart(PHONE) == 1


async def test_a_timeout_after_the_shop_applied_it_is_reconciled_as_added() -> None:
    w = await world()
    offer = await w.offer(PHONE)
    w.store.fault = "timeout_after_apply"

    first = await w.click(offer)
    again = await w.click(offer, key="click-0002")

    assert (first, again) == ("added", "already_added")
    assert w.adds() == 1 and await w.in_cart(PHONE) == 1  # read back, never sent again


async def test_an_applied_add_with_an_unreadable_reply_is_read_back_never_sent_again() -> None:
    w = await world()
    offer = await w.offer(PHONE)
    w.store.fault = "garbled_after_apply"  # 201, then a body that is not JSON

    first = await w.click(offer)
    again = await w.click(offer, key="click-0002")

    assert (first, again) == ("added", "already_added")
    assert w.adds() == 1 and await w.in_cart(PHONE) == 1


async def test_a_timeout_before_the_shop_applied_it_is_unknown_until_the_cart_says_so() -> None:
    w = await world()
    offer = await w.offer(PHONE)
    w.store.fault = "timeout_before_apply"

    first = await w.click(offer)
    soon = await w.click(offer, key="click-0002")  # the shop may still be running it
    w.now += SETTLE  # long after the send, the cart still shows nothing: it never landed
    second = await w.click(offer, key="click-0003")
    third = await w.click(offer, key="click-0004")

    assert (first, soon, second, third) == ("unknown", "unknown", "added", "already_added")
    assert w.adds() == 2 and await w.in_cart(PHONE) == 1  # one send lost, one applied


async def test_a_send_the_shop_applies_late_is_never_doubled_by_a_quick_click() -> None:
    w = await world()
    offer = await w.offer(PHONE)
    w.store.fault = "late_apply"

    first = await w.click(offer)  # our client gives up; the store keeps the request
    w.now += timedelta(seconds=5)
    quick = await w.click(offer, key="click-0002")  # cart still at baseline: read only
    w.store.apply_late()
    w.now += timedelta(seconds=5)
    later = await w.click(offer, key="click-0003")

    assert (first, quick, later) == ("unknown", "unknown", "added")
    assert w.adds() == 1 and await w.in_cart(PHONE) == 1


async def test_an_unanswered_send_is_only_read_inside_the_settle_window() -> None:
    w = await world()
    offer = await w.offer(PHONE)
    w.store.fault = "late_apply"
    await w.click(offer)
    w.now += timedelta(seconds=45)  # past the store's 30 s CPU limit, inside its 60 s timeout

    again = await w.click(offer, key="click-0002")

    assert again == "unknown" and w.adds() == 1


async def test_an_expired_or_missing_shop_cart_is_its_own_outcome() -> None:
    w = await world()
    offer = await w.offer(PHONE)

    missing = await w.click(offer, token=None)
    expired = await w.click(offer, key="click-0002", token="no-such-cart")
    fresh = await w.click(offer, key="click-0003")  # the widget read its cart again

    assert (missing, expired, fresh) == ("cart_expired", "cart_expired", "added")
    assert await w.in_cart(PHONE) == 1


async def test_a_shop_that_refuses_the_add_releases_the_offer() -> None:
    w = await world()
    offer = await w.offer(PHONE, 2)
    w.store.set_terms(PHONE, stock_quantity=5)
    await w.shop.add_to_cart(w.token, ItemRef(product=str(w.store.id_of(PHONE))), 4)  # storefront

    refused = await w.cart.confirm(w.catalog, w.key, offer, "click-0001", w.shop, w.token)
    w.store.set_terms(PHONE, stock_quantity=10)
    retried = await w.click(offer, key="click-0002")

    assert (refused.status, refused.detail) == ("refused", "out_of_stock")  # 4 + 2 > 5
    assert retried == "added" and await w.in_cart(PHONE) == 6


async def test_get_cart_reads_the_cart_the_shopper_really_has() -> None:
    from vagent.application.tools.shop import GetCartArgs, get_cart
    from vagent.application.tools.spec import ToolContext

    w = await world()
    await w.shop.add_to_cart(w.token, ItemRef(product=str(w.store.id_of(PHONE))), 2)  # storefront
    session = await w.sessions.get(w.key.scope, w.key.session_id)
    assert session is not None

    def ctx(token: str | None) -> ToolContext:
        return ToolContext(
            site_id="demo-electronics",
            session=session,
            lang="en",
            catalog=w.catalog,
            commerce=w.shop,
            shop_cart=token,
        )

    live = (await get_cart(GetCartArgs(), ctx(w.token))).result
    blind = (await get_cart(GetCartArgs(), ctx(None))).result

    assert live.count == 2 and live.items[0].product_id == PHONE  # type: ignore[attr-defined]
    assert live.note is None  # type: ignore[attr-defined]
    assert blind.count == 0 and "could not be read" in blind.note  # type: ignore[attr-defined]
