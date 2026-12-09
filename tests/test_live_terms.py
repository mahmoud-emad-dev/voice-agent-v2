"""On a commerce site, what the agent states or acts on comes from the shop's live terms.

The site's catalog is a synchronized copy (here: the electronics fixture with backend ids);
the shop is the fixture backend over the same catalog, whose terms a test changes "in the
shop" after the copy was made. What is checked: answers carry the live price and stock,
drop what the shop no longer sells, keep their hard constraints on the live terms, and say
so when the shop cannot be asked; proposals and confirmations use the live terms and refuse
without them.
"""

from collections.abc import Sequence
from dataclasses import replace

import pytest

from vagent.adapters.outbound.commerce.fixture import FixtureCommerce
from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.cart import CartService
from vagent.application.retrieval.profile import RetrievalProfile
from vagent.application.retrieval.service import SiteRetrieval, product_retriever
from vagent.application.services.catalog import CatalogError, CatalogService
from vagent.application.tools.shop import (
    GetProductArgs,
    ProposeAddToCartArgs,
    SearchProductsArgs,
    SearchProductsResult,
    get_product,
    propose_add_to_cart,
    search_products,
)
from vagent.application.tools.spec import ToolContext
from vagent.bootstrap import load_catalogs, load_sites
from vagent.domain.catalog import Catalog
from vagent.domain.commerce import CommerceError, ItemRef, LiveOffer, ProviderCart
from vagent.domain.sessions import Scope, Session

pytestmark = pytest.mark.anyio

SHOP = load_catalogs(load_sites())["demo-electronics"].catalog
SCOPE = Scope(tenant_id="demo", site_id="demo-electronics", visitor_id=None)


def synced(catalog: Catalog) -> Catalog:
    """The copy a sync makes: every product and variant carries the shop's id."""
    products = [
        p.model_copy(
            update={
                "external_id": p.id,
                "variants": [v.model_copy(update={"external_id": v.sku}) for v in p.variants],
            }
        )
        for p in catalog.products
    ]
    return catalog.model_copy(update={"products": products})


def changed(catalog: Catalog, sku: str, **terms: object) -> Catalog:
    """The shop's catalog with one product or variant on new terms."""
    products = []
    for p in catalog.products:
        if p.id == sku:
            p = p.model_copy(update=terms)
        variants = [v.model_copy(update=terms) if v.sku == sku else v for v in p.variants]
        products.append(p.model_copy(update={"variants": variants}))
    return catalog.model_copy(update={"products": products})


def without(catalog: Catalog, *skus: str) -> Catalog:
    products = [
        p.model_copy(update={"variants": [v for v in p.variants if v.sku not in skus]})
        for p in catalog.products
        if p.id not in skus
    ]
    return catalog.model_copy(update={"products": products})


class Down:
    """A shop that does not answer."""

    async def live_offers(self, refs: Sequence[ItemRef]) -> dict[ItemRef, LiveOffer]:
        raise CommerceError("unavailable", "timeout")

    async def read_cart(self, handle: str | None) -> ProviderCart:
        raise CommerceError("unavailable", "timeout")


async def context(shop: object, message: str = "") -> tuple[ToolContext, CartService]:
    store = InMemorySessionStore(idle_ttl_s=600, max_sessions=10)
    session: Session = await store.create(SCOPE)
    cart = CartService(store)
    ctx = ToolContext(
        site_id="demo-electronics",
        session=session,
        lang="en",
        message=message,
        catalog=CatalogService(synced(SHOP)),
        cart=cart,
        commerce=shop,  # type: ignore[arg-type]
    )
    return ctx, cart


# ---- answers --------------------------------------------------------------------------------


async def test_arabic_comparison_finds_named_phones_when_asking_about_the_camera() -> None:
    first, second = "Samsung Galaxy S23 Ultra", "Samsung Galaxy S22 Ultra"
    message = f"قارن لي بين {first} و {second}، وش الفرق بينهم في الكاميرا؟"
    ctx, _ = await context(FixtureCommerce(SHOP), message=message)
    assert ctx.catalog is not None
    profile = RetrievalProfile(name="products-lexical", version="v1", unit="product")
    ctx = replace(ctx, lang="ar", retrieval=SiteRetrieval(product_retriever(ctx.catalog, profile)))

    for query, product_id in ((first, "NB-PH-001"), (second, "NB-PH-002")):
        result = (await search_products(SearchProductsArgs(query=query), ctx)).result
        assert isinstance(result, SearchProductsResult)
        assert result.terms_verified is True
        assert result.products and result.products[0].id == product_id


async def test_a_search_quotes_the_shops_price_not_the_copys() -> None:
    shop = FixtureCommerce(changed(SHOP, "NB-PH-007", price=2499))
    ctx, _ = await context(shop)

    out = await search_products(SearchProductsArgs(brand="Fairphone"), ctx)

    by_id = {p.id: p for p in out.result.products}  # type: ignore[attr-defined]
    assert by_id["NB-PH-007"].price == 2499
    assert out.result.terms_verified is True  # type: ignore[attr-defined]


async def test_what_the_shop_no_longer_sells_is_not_offered() -> None:
    shop = FixtureCommerce(without(SHOP, "NB-PH-007"))
    ctx, _ = await context(shop)
    args = SearchProductsArgs(category="smartphones", limit=10)
    before = (await search_products(args, ctx)).result

    with pytest.raises(CatalogError) as refused:
        await get_product(GetProductArgs(product_id="NB-PH-007"), ctx)

    assert refused.value.code == "no_longer_sold"
    assert "NB-PH-007" not in [p.id for p in before.products]  # type: ignore[attr-defined]


async def test_a_named_phone_stays_when_the_size_asked_for_is_not_an_option() -> None:
    ctx, _ = await context(FixtureCommerce(SHOP), message="Samsung Galaxy S22 Ultra 1024 GB")
    assert ctx.catalog is not None
    profile = RetrievalProfile(name="products-lexical", version="v1", unit="product")
    ctx = replace(ctx, retrieval=SiteRetrieval(product_retriever(ctx.catalog, profile)))
    args = SearchProductsArgs(query="Samsung Galaxy S22 Ultra", storage_gb=1024)

    result = (await search_products(args, ctx)).result

    assert isinstance(result, SearchProductsResult)
    assert result.terms_verified is True and result.products[0].id == "NB-PH-002"
    assert "1024 GB is not among" in (result.note or "")


async def test_a_price_limit_holds_on_the_live_price() -> None:
    copy = CatalogService(synced(SHOP))
    phone = copy.get("NB-PH-007")
    shop = FixtureCommerce(changed(SHOP, "NB-PH-007", price=phone.price + 500))
    ctx, _ = await context(shop)

    out = await search_products(
        SearchProductsArgs(category="smartphones", max_price=phone.price, limit=10), ctx
    )

    assert "NB-PH-007" not in [p.id for p in out.result.products]  # type: ignore[attr-defined]


async def test_an_option_the_shop_dropped_is_no_longer_offered() -> None:
    shop = FixtureCommerce(without(SHOP, "NB-PH-001-LAVENDER-512"))
    ctx, _ = await context(shop)

    details = (await get_product(GetProductArgs(product_id="NB-PH-001"), ctx)).result

    assert "512" not in details.options["storage"]  # type: ignore[attr-defined]
    assert all(v.options.get("storage") != "512" for v in details.variants)  # type: ignore[attr-defined]


async def test_when_the_shop_cannot_be_asked_the_answer_says_so() -> None:
    ctx, _ = await context(Down())

    found = (await search_products(SearchProductsArgs(category="smartphones"), ctx)).result
    details = (await get_product(GetProductArgs(product_id="NB-PH-007"), ctx)).result

    assert found.terms_verified is False and "may have changed" in found.note  # type: ignore[attr-defined]
    assert details.terms_verified is False and details.note  # type: ignore[attr-defined]
    assert found.products  # type: ignore[attr-defined]  # the copy still answers


# ---- actions --------------------------------------------------------------------------------


async def test_a_proposal_offers_the_shops_price() -> None:
    shop = FixtureCommerce(changed(SHOP, "NB-PH-001-LAVENDER-256", price=4111))
    ctx, _ = await context(shop)

    out = await propose_add_to_cart(
        ProposeAddToCartArgs(product_id="NB-PH-001", variant="256"), ctx
    )

    assert out.result.unit_price == 4111  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("shop", "code"),
    [
        (Down(), "shop_unavailable"),
        (FixtureCommerce(without(SHOP, "NB-PH-001-LAVENDER-256")), "no_longer_sold"),
        (FixtureCommerce(changed(SHOP, "NB-PH-001-LAVENDER-256", stock_quantity=1)),
         "not_enough_stock"),
        (FixtureCommerce(changed(SHOP, "NB-PH-001-LAVENDER-256", stock_status="outofstock")),
         "out_of_stock"),
    ],
)  # fmt: skip
async def test_no_proposal_without_the_shops_word(shop: object, code: str) -> None:
    ctx, _ = await context(shop)

    with pytest.raises(CatalogError) as refused:
        await propose_add_to_cart(
            ProposeAddToCartArgs(product_id="NB-PH-001", variant="256", quantity=2), ctx
        )

    assert refused.value.code == code


async def test_a_confirmation_checks_the_shop_again() -> None:
    shop = FixtureCommerce(SHOP)
    ctx, cart = await context(shop)
    catalog = ctx.catalog
    assert catalog is not None
    first = await cart.propose(catalog, ctx.session.key, "NB-PH-001", 1, "256", shop)
    second = await cart.propose(catalog, ctx.session.key, "NB-PH-007", 1, None, shop)

    token = (await shop.read_cart(None)).handle  # the storefront's cart in this browser
    key = ctx.session.key

    shop.catalog = changed(SHOP, "NB-PH-001-LAVENDER-256", price=4111)
    repriced = await cart.confirm(catalog, key, first.proposal_id, "click-01", shop, token)
    down = await cart.confirm(catalog, key, second.proposal_id, "click-02", Down(), token)  # type: ignore[arg-type]
    added = await cart.confirm(catalog, key, second.proposal_id, "click-03", shop, token)

    assert repriced.status == "changed" and repriced.line is not None
    assert repriced.line.unit_price == 4111
    assert (down.status, down.detail) == ("refused", "unavailable")
    assert added.status == "added"
