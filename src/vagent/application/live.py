"""Live terms: a price or stock level the agent states, or acts on, comes from the shop.

The synchronized catalog (catalog_sync.py) finds products; the shop's backend says what they
cost and whether they can be bought right now. Tools on a commerce site pass the products
they are about to return through `check`: each one is re-priced from its live offer, an
option the shop no longer sells is dropped, and a product with nothing left to sell is
dropped. When the shop cannot be asked, the catalog's copy is returned marked unverified,
and the answer must say the terms may have changed; an action (a cart proposal) is refused
instead (cart.py).
"""

from collections.abc import Sequence
from dataclasses import dataclass

import structlog

from vagent.application.ports import CommercePort
from vagent.domain.catalog import Product, StockStatus, Variant
from vagent.domain.commerce import CommerceError, ItemRef, LiveOffer

logger = structlog.stdlib.get_logger("vagent.live")

UNVERIFIED_NOTE = (
    "the shop could not be asked just now: prices and stock are from the last catalog update "
    "and may have changed; say so if you state them"
)
_BEST_FIRST: tuple[StockStatus, ...] = ("instock", "onbackorder", "outofstock")


@dataclass(frozen=True)
class Checked:
    products: list[Product]  # as the shop sells them now, in the order given
    gone: list[str]  # ids of products the shop no longer sells
    verified: bool  # False: the shop could not be asked; `products` are the catalog's copy


def refs_of(product: Product) -> list[ItemRef]:
    """The shop's items behind a product: each variant, or the product itself."""
    if product.external_id is None:
        return []
    if product.variants:
        return [
            ItemRef(product=product.external_id, variation=v.external_id)
            for v in product.variants
            if v.external_id is not None
        ]
    return [ItemRef(product=product.external_id)]


def ref_for(product: Product, variant: Variant | None) -> ItemRef | None:
    """The shop's item for one line: the variant's, or the product's when it has none."""
    if product.external_id is None:
        return None
    if variant is None:
        return ItemRef(product=product.external_id)
    if variant.external_id is None:
        return None
    return ItemRef(product=product.external_id, variation=variant.external_id)


async def check(commerce: CommercePort, products: Sequence[Product]) -> Checked:
    refs = [ref for p in products for ref in refs_of(p)]
    try:
        offers = await commerce.live_offers(refs)
    except CommerceError as error:
        logger.warning("live terms unavailable", kind=error.kind, items=len(refs))
        return Checked(list(products), [], verified=False)
    live, gone = [], []
    for product in products:
        current = with_offers(product, offers)
        if current is None:
            gone.append(product.id)
        else:
            live.append(current)
    return Checked(live, gone, verified=True)


def with_offers(product: Product, offers: dict[ItemRef, LiveOffer]) -> Product | None:
    """The product on the shop's live terms; None when nothing of it is sold now."""
    if not product.variants:
        offer = offers.get(ItemRef(product=product.external_id or ""))
        if offer is None or not offer.purchasable:
            return None
        return product.model_copy(update=_terms(offer))
    variants = []
    for variant in product.variants:
        offer = offers.get(ref_for(product, variant))  # type: ignore[arg-type]
        if offer is not None and offer.purchasable:
            variants.append(variant.model_copy(update=_terms(offer)))
    if not variants:
        return None
    cheapest = min(variants, key=lambda v: v.price)
    counts = [v.stock_quantity for v in variants]
    statuses = {v.stock_status for v in variants}
    return product.model_copy(
        update={
            "variants": variants,
            "price": cheapest.price,
            "regular_price": max(cheapest.regular_price, cheapest.price),
            "price_max": max(v.price for v in variants),
            "stock_status": next(s for s in _BEST_FIRST if s in statuses),
            "stock_quantity": None if None in counts else sum(c or 0 for c in counts),
            # An option no longer sold is not offered any more.
            "options": {
                axis: [x for x in values if any(v.options.get(axis) == x for v in variants)]
                for axis, values in product.options.items()
            },
        }
    )


def _terms(offer: LiveOffer) -> dict[str, object]:
    return {
        "price": offer.price,
        "regular_price": offer.regular_price,
        "stock_status": offer.stock_status,
        "stock_quantity": 0 if offer.stock_status == "outofstock" else offer.max_quantity,
    }


def same_price(a: float, b: float) -> bool:
    """Equal to the cent (prices are floats read from minor units)."""
    return round(a * 100) == round(b * 100)
