"""A commerce backend made of a fixture catalog: the same port as WooCommerce, no network.

It answers live offers from the catalog it holds (replace `catalog` to change prices or stock
"in the shop" after a sync), keeps carts in memory by handle, and knows only the orders it
is given, with the returns recorded against them (replace `orders` to change an order "in
the shop": refunded, say). Tests and offline evaluations use it to run the application's
commerce code without a store; the contract tests hold it and the WooCommerce adapter to the
same meaning.
"""

import secrets
from collections.abc import Sequence

from vagent.domain.catalog import Catalog, Product, Variant
from vagent.domain.commerce import (
    CommerceError,
    ItemRef,
    LiveOffer,
    OrderProof,
    OrderView,
    ProviderCart,
    ProviderCartLine,
    ReturnReason,
    ReturnReceipt,
)


def ref_of(product: Product, variant: Variant | None = None) -> ItemRef:
    """How a fixture item is addressed: backend ids when it has them, else its SKUs."""
    return ItemRef(
        product=product.external_id or product.id,
        variation=(variant.external_id or variant.sku) if variant else None,
    )


class FixtureCommerce:
    def __init__(
        self, catalog: Catalog, orders: Sequence[tuple[OrderProof, OrderView]] = ()
    ) -> None:
        self.catalog = catalog
        self._carts: dict[str, tuple[ProviderCartLine, ...]] = {}
        self.orders = list(orders)
        self._returns: dict[int, list[ReturnReceipt]] = {}

    def _find(self, ref: ItemRef) -> tuple[Product, Variant | None] | None:
        for product in self.catalog.products:
            if ref_of(product) != ItemRef(product=ref.product):
                continue
            if ref.variation is None:
                return (product, None) if not product.variants else None
            variant = next((v for v in product.variants if ref_of(product, v) == ref), None)
            return (product, variant) if variant else None
        return None

    async def live_offers(self, refs: Sequence[ItemRef]) -> dict[ItemRef, LiveOffer]:
        offers = {}
        for ref in refs:
            found = self._find(ref)
            if found is None:
                continue
            product, variant = found
            item = variant or product
            offers[ref] = LiveOffer(
                ref=ref,
                price=item.price,
                regular_price=item.regular_price,
                stock_status=item.stock_status,
                purchasable=True,
                max_quantity=item.stock_quantity,
            )
        return offers

    async def read_cart(self, handle: str | None) -> ProviderCart:
        continued = handle is None or handle in self._carts
        if handle is None or handle not in self._carts:
            handle = secrets.token_urlsafe(16)
            self._carts[handle] = ()
        return self._cart(handle).model_copy(update={"continued": continued})

    async def add_to_cart(self, handle: str, ref: ItemRef, quantity: int) -> ProviderCart:
        if handle not in self._carts:
            raise CommerceError("rejected", "cart_expired")
        found = self._find(ref)
        if found is None:
            raise CommerceError("invalid_item", "no such product or variation")
        product, variant = found
        item = variant or product
        lines = self._carts[handle]
        have = sum(line.quantity for line in lines if line.ref == ref)
        if item.stock_status == "outofstock" or (
            item.stock_quantity is not None and have + quantity > item.stock_quantity
        ):
            raise CommerceError("out_of_stock", "not enough stock")
        key = f"{ref.product}:{ref.variation or ''}"
        line = next((x for x in lines if x.key == key), None)
        if line is None:
            line = ProviderCartLine(
                key=key,
                ref=ref,
                sku=variant.sku if variant else product.id,
                name=product.name.en,
                options=variant.options if variant else {},
                quantity=quantity,
                unit_price=item.price,
            )
            self._carts[handle] = (*lines, line)
        else:
            more = line.model_copy(update={"quantity": line.quantity + quantity})
            self._carts[handle] = tuple(more if x is line else x for x in lines)
        return self._cart(handle)

    async def order(self, proof: OrderProof) -> OrderView | None:
        return next(
            (
                view
                for known, view in self.orders
                if known.order_id == proof.order_id
                and known.order_key == proof.order_key
                and known.email.lower() == proof.email.lower()
            ),
            None,
        )

    async def returns(self, proof: OrderProof) -> list[ReturnReceipt]:
        view = await self.order(proof)
        return list(self._returns.get(view.order_id, ())) if view else []

    async def request_return(
        self, proof: OrderProof, item: str, quantity: int, reason: ReturnReason, reference: str
    ) -> ReturnReceipt:
        view = await self.order(proof)
        if view is None:
            raise CommerceError("not_found", "order")
        line = next((x for x in view.items if x.name == item), None)
        if line is None or quantity > line.quantity:
            raise CommerceError("invalid_item", "not in the order")
        held = self._returns.setdefault(view.order_id, [])
        if (known := next((r for r in held if r.reference == reference), None)) is not None:
            return known
        # The shop's own rule: one open return per order line.
        if any(r.item == item for r in held):
            raise CommerceError("rejected", "already requested")
        receipt = ReturnReceipt(
            return_id=f"R{view.order_id}-{len(held) + 1}",
            reference=reference,
            order_id=view.order_id,
            item=item,
            quantity=quantity,
            reason=reason,
        )
        held.append(receipt)
        return receipt

    async def aclose(self) -> None:
        return None

    def _cart(self, handle: str) -> ProviderCart:
        lines = self._carts[handle]
        subtotal = round(sum(x.quantity * x.unit_price for x in lines), 2)
        return ProviderCart(
            handle=handle,
            cart_id=handle,  # the fixture never re-issues handles
            lines=lines,
            subtotal=subtotal,
            currency=self.catalog.currency,
        )
