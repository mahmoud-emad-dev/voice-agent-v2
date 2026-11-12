"""Cart offers and their confirmation: exact terms from the catalog, one effect per offer."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.cart import CartService, options_in
from vagent.application.services.catalog import CatalogError, CatalogService, ProductQuery
from vagent.bootstrap import load_catalogs, load_sites
from vagent.domain.catalog import Catalog, Category, Localized
from vagent.domain.sessions import Scope, SessionKey

SCOPE = Scope(tenant_id="demo", site_id="demo-electronics")

pytestmark = pytest.mark.anyio

CATALOG = load_catalogs(load_sites())["demo-electronics"]


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


async def setup() -> tuple[CartService, InMemorySessionStore, SessionKey, Clock]:
    store = InMemorySessionStore(idle_ttl_s=600, max_sessions=10)
    clock = Clock()
    session = await store.create(SCOPE)
    return CartService(store, clock=clock), store, session.key, clock


async def test_an_offer_takes_its_exact_terms_from_the_catalog() -> None:
    cart, store, sid, _ = await setup()

    offer = await cart.propose(CATALOG, sid, "NB-PH-001", 2, "512GB")

    line = offer.line
    assert (line.sku, line.options, line.quantity) == (
        "NB-PH-001-LAVENDER-512",
        {"storage": "512"},
        2,
    )
    assert line.unit_price == 5199  # the 512 variant's price, not the product's lowest
    session = await store.get(sid.scope, sid.session_id)
    assert session is not None and session.cart.lines == ()  # offering adds nothing


async def test_a_colour_family_word_names_the_one_colour_of_that_family() -> None:
    cart, _, sid, _ = await setup()

    offer = await cart.propose(CATALOG, sid, "NB-CT-001", 1, "blue")  # options: cobalt-blue

    assert offer.line.options == {"color": "cobalt-blue"}


@pytest.mark.parametrize(
    ("product", "variant", "code"),
    [
        ("NB-PH-001", None, "choose_option"),  # storage not chosen
        ("NB-PH-001", "2048", "unknown_option"),
        ("NB-PH-001", "gold 256", "unknown_option"),  # no color axis on this phone
        ("NB-PH-009", "titanium 256", "unknown_option"),  # natural or black titanium
        ("NB-EB-004", None, "out_of_stock"),
        ("NB-XX-999", None, "unknown_product"),
    ],
)
async def test_an_offer_that_cannot_be_exact_is_refused(
    product: str, variant: str | None, code: str
) -> None:
    cart, _, sid, _ = await setup()
    with pytest.raises(CatalogError) as refused:
        await cart.propose(CATALOG, sid, product, 1, variant)
    assert refused.value.code == code


async def test_more_than_the_stock_is_refused() -> None:
    cart, _, sid, _ = await setup()
    with pytest.raises(CatalogError, match="only 7 left"):
        await cart.propose(CATALOG, sid, "NB-PH-001", 8, "256")


async def test_confirm_adds_the_line_once_however_often_it_is_clicked() -> None:
    cart, store, sid, _ = await setup()
    offer = await cart.propose(CATALOG, sid, "NB-PH-001", 1, "256")

    first = await cart.confirm(CATALOG, sid, offer.proposal_id, "click-0001")
    again = await cart.confirm(CATALOG, sid, offer.proposal_id, "click-0001")  # a retry
    other = await cart.confirm(CATALOG, sid, offer.proposal_id, "click-0002")  # a second click
    racing = await asyncio.gather(
        *(cart.confirm(CATALOG, sid, offer.proposal_id, f"race-{i:04}") for i in range(5))
    )

    assert first.status == "added"
    assert {again.status, other.status, *(r.status for r in racing)} == {"already_added"}
    session = await store.get(sid.scope, sid.session_id)
    assert session is not None and session.cart.count == 1 and session.cart.subtotal == 4699


async def test_two_offers_of_one_variant_add_up() -> None:
    cart, store, sid, _ = await setup()
    for _ in range(2):
        offer = await cart.propose(CATALOG, sid, "NB-PH-001", 1, "256")
        await cart.confirm(CATALOG, sid, offer.proposal_id, f"key-{offer.proposal_id}")

    session = await store.get(sid.scope, sid.session_id)
    assert session is not None and [(x.sku, x.quantity) for x in session.cart.lines] == [
        ("NB-PH-001-LAVENDER-256", 2)
    ]


async def test_a_price_change_since_the_offer_is_revalidated_not_added() -> None:
    cart, store, sid, _ = await setup()
    offer = await cart.propose(CATALOG, sid, "NB-PH-001", 1, "256")
    repriced = CatalogService(_repriced(CATALOG.catalog, "NB-PH-001-LAVENDER-256", 4999))

    result = await cart.confirm(repriced, sid, offer.proposal_id, "click-0001")

    assert result.status == "changed" and result.line is not None
    assert result.line.unit_price == 4999
    session = await store.get(sid.scope, sid.session_id)
    assert session is not None and session.cart.lines == ()


async def test_an_old_or_foreign_offer_is_expired() -> None:
    cart, store, sid, clock = await setup()
    offer = await cart.propose(CATALOG, sid, "NB-PH-001", 1, "256")
    other = (await store.create(SCOPE)).key

    foreign = await cart.confirm(CATALOG, other, offer.proposal_id, "click-0001")
    clock.now += timedelta(minutes=16)
    late = await cart.confirm(CATALOG, sid, offer.proposal_id, "click-0002")

    assert (foreign.status, late.status) == ("expired", "expired")


def _repriced(catalog: Catalog, sku: str, price: float) -> Catalog:
    products = []
    for p in catalog.products:
        variants = [
            v.model_copy(update={"price": price}) if v.sku == sku else v for v in p.variants
        ]
        products.append(p.model_copy(update={"variants": variants}))
    return catalog.model_copy(update={"products": products})


def synced_style() -> CatalogService:
    """The demo catalog, sizes spelled the way catalog sync spells them ("512-gb", "1-tb")."""
    spell = {"256": "256-gb", "512": "512-gb", "1024": "1-tb"}
    products = []
    for p in CATALOG.catalog.products:
        if "storage" in p.options:
            p = p.model_copy(
                update={
                    "options": {
                        **p.options,
                        "storage": [spell.get(v, v) for v in p.options["storage"]],
                    },
                    "variants": [
                        v.model_copy(
                            update={
                                "options": {
                                    **v.options,
                                    "storage": spell.get(
                                        v.options["storage"], v.options["storage"]
                                    ),
                                }
                            }
                        )
                        for v in p.variants
                    ],
                }
            )
        products.append(p)
    return CatalogService(CATALOG.catalog.model_copy(update={"products": products}))


def test_a_shops_size_options_are_named_by_their_plain_size() -> None:
    synced = synced_style()
    phone = synced.get("NB-PH-001")

    assert options_in(phone, "512", synced) == {"storage": "512-gb"}
    assert options_in(phone, "512 GB", synced) == {"storage": "512-gb"}
    assert options_in(phone, "1 TB", synced) == {"storage": "1-tb"}
    assert synced.storage_offers(phone, ProductQuery(storage_gb=1024))[0].options == {
        "storage": "1-tb"
    }
    assert "NB-PH-001" in [p.id for p in synced.search(ProductQuery(storage_gb=512)).products]


def test_only_categories_that_hold_products_are_offered() -> None:
    empty = Category(
        slug="uncategorized", parent=None, name=Localized(en="Uncategorized", ar="غير مصنف")
    )
    catalog = CatalogService(
        CATALOG.catalog.model_copy(update={"categories": [*CATALOG.catalog.categories, empty]})
    )

    slugs = catalog.category_slugs()

    assert "uncategorized" not in slugs
    assert {"smartphones", "laptops"} <= set(slugs)
