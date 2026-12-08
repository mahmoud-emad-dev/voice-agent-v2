"""The guided checkout: edits and the order, on the shopper's own shop cart.

The shop owns the cart, prices, discounts, delivery, payment options and the order (no
second cart or order database). Routine reversible edits (quantity, remove, coupon, address,
delivery) apply on the visitor's click and answer with the shop's cart after them. Placing
the order is the one consequential effect:

1. the visitor confirms a revision (a digest of lines, prices, discounts, address, delivery,
   payment method and total) with a fresh idempotency key; model text never places an order;
2. the cart is read again and its revision recomputed: any difference -> "stale", nothing sent;
3. the key is claimed under a per-cart lock, so retries, double clicks and reconnects with the
   same key get the first outcome, and a second key while one is pending gets "in_progress";
4. the order is sent once and never retried. The shop empties the cart when it places an
   order, so even a lost claim (a restart) cannot place the same cart twice.
"""

import asyncio
import hashlib
from collections import OrderedDict
from typing import Any, Literal, Protocol

import structlog
from pydantic import BaseModel

from vagent.domain.checkout import Address, CartOp, CheckoutView, PlacedOrder, cart_id
from vagent.domain.commerce import CommerceError, EffectOutcomeUnknown

logger = structlog.stdlib.get_logger("vagent.checkout")

MAX_REMEMBERED = 500  # placed-order outcomes kept for repeats (oldest dropped first)


class CheckoutShop(Protocol):
    async def checkout_view(self, handle: str) -> CheckoutView: ...
    async def change_cart(
        self, handle: str, op: CartOp, value: str, quantity: int = 0
    ) -> CheckoutView: ...
    async def set_customer(self, handle: str, address: Address) -> CheckoutView: ...
    async def select_rate(self, handle: str, package_id: int, rate_id: str) -> CheckoutView: ...
    async def place_order(
        self, handle: str, address: Address, payment_method: str
    ) -> dict[str, Any]: ...


PlaceStatus = Literal["placed", "stale", "in_progress", "refused", "unknown", "incomplete"]


class PlaceResult(BaseModel):
    status: PlaceStatus
    order: PlacedOrder | None = None
    view: CheckoutView | None = None
    revision: str | None = None
    detail: str | None = None


class CheckoutService:
    def __init__(self) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._orders: OrderedDict[tuple[str, str], PlacedOrder] = OrderedDict()

    async def view(self, shop: CheckoutShop, handle: str) -> CheckoutView:
        return await shop.checkout_view(handle)

    async def change(
        self, shop: CheckoutShop, handle: str, op: CartOp, value: str, quantity: int = 0
    ) -> CheckoutView:
        if op == "set_quantity" and not 1 <= quantity <= 99:
            raise CommerceError("rejected", "quantity")
        view = await shop.change_cart(handle, op, value, quantity)
        logger.info("checkout.cart_changed", op=op, lines=len(view.lines))
        return view

    async def place(
        self,
        shop: CheckoutShop,
        handle: str,
        *,
        revision: str,
        idempotency_key: str,
        payment_method: str,
        address: Address,
    ) -> PlaceResult:
        cart = _digest(handle)
        async with self._locks.setdefault(cart, asyncio.Lock()):
            seen = self._orders.get((cart, idempotency_key))
            if seen is not None:  # a repeat of this confirmation: its first outcome
                return PlaceResult(
                    status="placed" if seen.status == "placed" else "unknown", order=seen
                )
            if any(o.status == "pending" for (c, _), o in self._orders.items() if c == cart):
                return PlaceResult(status="in_progress")
            if address.email:
                await shop.set_customer(handle, address)
            view = await shop.checkout_view(handle)
            now = view.revision(payment_method)
            if now != revision:
                logger.info("checkout.stale_confirmation")
                return PlaceResult(status="stale", view=view, revision=now)
            if not view.lines or not address.complete or payment_method not in view.payment_methods:
                return PlaceResult(status="incomplete", view=view, revision=now)
            pending = PlacedOrder(
                idempotency_key=idempotency_key, revision=revision, status="pending"
            )
            self._remember(cart, pending)
        try:  # outside the lock: a repeat meanwhile answers from the pending claim
            reply = await shop.place_order(handle, address, payment_method)
        except EffectOutcomeUnknown as error:
            self._remember(
                cart, pending.model_copy(update={"status": "failed", "detail": "unknown"})
            )
            logger.warning("checkout.order_unknown", error=str(error))
            return PlaceResult(status="unknown", detail="check your orders before trying again")
        except CommerceError as error:
            self._orders.pop((cart, idempotency_key), None)  # nothing placed: may try again
            logger.info("checkout.order_refused", kind=error.kind, code=error.detail)
            return PlaceResult(status="refused", detail=error.detail)
        order = pending.model_copy(
            update={
                "status": "placed",
                "order_id": reply["order_id"],
                "total": view.totals.total,  # the confirmed revision's total
                "currency": view.totals.currency,
                "payment_method": payment_method,
            }
        )
        self._remember(cart, order)
        logger.info(
            "checkout.order_placed",
            order_id=order.order_id,
            total=order.total,
            payment=payment_method,
        )
        return PlaceResult(status="placed", order=order)

    def _remember(self, cart: str, order: PlacedOrder) -> None:
        self._orders[(cart, order.idempotency_key)] = order
        while len(self._orders) > MAX_REMEMBERED:
            self._orders.popitem(last=False)


def _digest(handle: str) -> str:
    """Which cart, without keeping the token itself."""
    return hashlib.sha256(cart_id(handle).encode()).hexdigest()[:16]
