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
   order, so even a lost claim cannot place the same cart twice.

Claims are kept in an OrderClaims store (PostgreSQL on a deployment), so a restart keeps
them: a repeat of a key whose send was cut off by the restart answers "unknown", never a
second send. A pending claim older than SETTLE no longer blocks other keys (the revision
check then sees the cart the shop left).
"""

import asyncio
import hashlib
import secrets
from collections import OrderedDict
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

import structlog
from pydantic import BaseModel

from vagent.domain.checkout import Address, CartOp, CheckoutView, PlacedOrder, cart_id
from vagent.domain.commerce import CommerceError, EffectOutcomeUnknown
from vagent.domain.page import CheckoutStep
from vagent.domain.sessions import Scope
from vagent.domain.spoken_confirmation import ReadOut, Refusal, check_answer, misheard

logger = structlog.stdlib.get_logger("vagent.checkout")

# How long the details a visitor gave are kept for their cart (in memory only, never stored or
# logged), and dropped at once when the order is placed.
ADDRESS_KEPT = timedelta(hours=1)
MAX_REMEMBERED = 500  # in-memory claims kept for repeats (oldest dropped first)
SETTLE = timedelta(seconds=90)  # above the shop's longest request (see application/cart.py)


class OrderClaims(Protocol):
    """One order claim per (site, cart, confirmation key), kept across restarts."""

    async def get(self, scope: Scope, cart: str, key: str) -> PlacedOrder | None: ...
    async def busy(self, scope: Scope, cart: str, since: datetime) -> bool:
        """A pending claim on this cart made after `since`."""
        ...

    async def put(self, scope: Scope, cart: str, order: PlacedOrder) -> None: ...
    async def drop(self, scope: Scope, cart: str, key: str) -> None: ...


class InMemoryOrderClaims:
    """Claims in this process (development and tests)."""

    def __init__(self) -> None:
        self._orders: OrderedDict[tuple[str, str, str], PlacedOrder] = OrderedDict()

    async def get(self, scope: Scope, cart: str, key: str) -> PlacedOrder | None:
        return self._orders.get((scope.site_id, cart, key))

    async def busy(self, scope: Scope, cart: str, since: datetime) -> bool:
        return any(
            o.status == "pending" and (o.at is None or o.at > since)
            for (site, c, _), o in self._orders.items()
            if (site, c) == (scope.site_id, cart)
        )

    async def put(self, scope: Scope, cart: str, order: PlacedOrder) -> None:
        self._orders[(scope.site_id, cart, order.idempotency_key)] = order
        while len(self._orders) > MAX_REMEMBERED:
            self._orders.popitem(last=False)

    async def drop(self, scope: Scope, cart: str, key: str) -> None:
        self._orders.pop((scope.site_id, cart, key), None)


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


PlaceStatus = Literal[
    "placed", "stale", "in_progress", "refused", "unknown", "incomplete", "not_confirmed"
]


# How long a summary read out still counts as heard; later the order is read in full again.
HEARD_WITHIN = timedelta(minutes=5)


class PlaceResult(BaseModel):
    status: PlaceStatus
    order: PlacedOrder | None = None
    view: CheckoutView | None = None
    revision: str | None = None
    detail: str | None = None


class CheckoutService:
    def __init__(self, claims: OrderClaims | None = None) -> None:
        self._locks: dict[str, asyncio.Lock] = {}
        self._claims = claims or InMemoryOrderClaims()
        # Per cart: the payment method the visitor last chose in the checkout (it lives in
        # the widget, not the shop), and the summary the agent last read out loud.
        self._payments: OrderedDict[str, str] = OrderedDict()
        self._readouts: OrderedDict[str, ReadOut] = OrderedDict()
        # The order last read out and when, kept after its question was closed: a visitor who
        # was misheard is asked again, not read the same summary again.
        self._heard: OrderedDict[str, ReadOut] = OrderedDict()
        self._addresses: OrderedDict[str, tuple[Address, datetime]] = OrderedDict()
        self._shown: OrderedDict[str, tuple[CheckoutStep, int]] = OrderedDict()

    def note_payment(self, handle: str, payment_method: str) -> None:
        if payment_method:
            _bounded(self._payments, _digest(handle), payment_method)

    def payment(self, handle: str) -> str | None:
        return self._payments.get(_digest(handle))

    async def set_address(self, shop: CheckoutShop, handle: str, address: Address) -> CheckoutView:
        """The visitor's details, on the shop's cart and remembered for it. A signed-in
        customer's cart does not keep them: the shop ties an address to the login, which only
        the visitor's browser holds, and the next read of the cart comes back without one."""
        view = await shop.set_customer(handle, address)
        _bounded(self._addresses, _digest(handle), (address, datetime.now(UTC)))
        return view

    def with_address(self, handle: str, view: CheckoutView) -> CheckoutView:
        """The view with the details the visitor gave, where the shop's cart has none."""
        cart = _digest(handle)
        address, at = self._addresses.get(cart, (None, None))
        if address is None or at is None or view.address.complete:
            return view
        if datetime.now(UTC) - at > ADDRESS_KEPT:
            del self._addresses[cart]
            return view
        return view.model_copy(update={"address": address})

    async def fill(
        self, shop: CheckoutShop, handle: str, view: CheckoutView, given: dict[str, str]
    ) -> CheckoutView:
        """Details the visitor told the agent, on top of what the cart already has. The shop
        takes an address only when it is whole: until then the part given is remembered (as
        above) and shown."""
        address = view.address.model_copy(update=given)
        if view.takes(address):
            view = await self.set_address(shop, handle, address)
            return self.with_address(handle, view)
        _bounded(self._addresses, _digest(handle), (address, datetime.now(UTC)))
        return view.model_copy(update={"address": address})

    def shown(self, handle: str) -> tuple[CheckoutStep, int] | None:
        """The step the agent last showed and asked about, and in which turn."""
        return self._shown.get(_digest(handle))

    def show(self, handle: str, step: CheckoutStep, turn: int) -> None:
        """The agent shows an earlier step than the review. A question about the order that was
        still open is closed: a yes now answers this step, and never places the order."""
        cart = _digest(handle)
        self._readouts.pop(cart, None)
        _bounded(self._shown, cart, (step, turn))

    def readout(self, handle: str) -> ReadOut | None:
        return self._readouts.get(_digest(handle))

    def read_out(self, handle: str, view: CheckoutView, asked_in: str) -> ReadOut | None:
        """Record the summary the agent reads and the question it asks; None when the order
        cannot be placed yet (no payment chosen, details missing, empty cart)."""
        payment = self.payment(handle)
        if not view.lines or not view.takes(view.address) or payment not in view.payment_methods:
            return None
        assert payment is not None
        revision = view.revision(payment)
        now = datetime.now(UTC)
        last = self._heard.get(_digest(handle))
        heard = False
        if last is not None and last.revision == revision and now - last.asked_at < HEARD_WITHIN:
            # Reviewed twice in one turn, the visitor has not heard it in between.
            heard = last.heard if last.asked_in == asked_in else True
        earlier = self._readouts.get(_digest(handle))
        if (
            earlier is not None
            and earlier.revision == revision
            and earlier.payment_method == payment
            and earlier.asked_in != asked_in
        ):
            # The same order read out again (the model reviews once more before confirming):
            # the visitor already heard it in an earlier turn, so their "confirm" now answers
            # that question. A fresh read-out would make it a same-turn answer and re-ask.
            # The re-reading turn is an asking turn too: after "review it again", the next
            # "yes" answers it instead of being refused as not the next turn.
            again = earlier.model_copy(
                update={
                    "asked_at": now,
                    "heard": heard,
                    "asked_again_in": (*earlier.asked_again_in, asked_in)[-4:],
                }
            )
            _bounded(self._readouts, _digest(handle), again)
            _bounded(self._heard, _digest(handle), again.model_copy(update={"asked_in": asked_in}))
            return again
        readout = ReadOut(
            revision=revision,
            payment_method=payment,
            total=view.totals.total,
            currency=view.totals.currency,
            asked_at=now,
            asked_in=asked_in,
            heard=heard,
            key=f"voice-{revision}-{secrets.token_hex(6)}",
        )
        _bounded(self._readouts, _digest(handle), readout)
        _bounded(self._heard, _digest(handle), readout)
        return readout

    async def place_spoken(
        self,
        shop: CheckoutShop,
        handle: str,
        *,
        scope: Scope,
        words: str,
        asr_confidence: float | None,
        later_visitor_turns: list[str],
        asked_again_at: datetime | None = None,
    ) -> PlaceResult:
        """Place the order the agent read out, if the visitor's next turn confirms it. A
        refusal consumes nothing but the question: the agent reads the summary again."""
        cart = _digest(handle)
        readout = self._readouts.get(cart)
        if readout is not None and (seen := await self._claims.get(scope, cart, readout.key)):
            # A repeat of a confirmation already acted on: its first outcome, nothing new.
            return PlaceResult(
                status="placed" if seen.status == "placed" else "unknown", order=seen
            )
        if readout is not None and asked_again_at is not None:
            readout = readout.model_copy(update={"asked_at": asked_again_at})
        why: Refusal | Literal["misheard"] | None
        why = check_answer(readout, words, asr_confidence, datetime.now(UTC), later_visitor_turns)
        if readout is not None and why is None and self.payment(handle) != readout.payment_method:
            why = "changed"  # the payment was switched after the read-out
        if why is not None or readout is None:
            if readout is not None and why == "unclear" and misheard(words):
                # Asked again in this turn, about the same order: the next turn answers it.
                again = {
                    "asked_at": datetime.now(UTC),
                    "asked_again_in": (*readout.asked_again_in, words)[-4:],
                }
                _bounded(self._readouts, cart, readout.model_copy(update=again))
                why = "misheard"
            elif why not in ("no_question", "same_turn"):
                self._readouts.pop(cart, None)  # only a fresh read-out can be confirmed now
            logger.info("checkout.spoken_not_confirmed", reason=why)
            return PlaceResult(status="not_confirmed", detail=why)
        return await self.place(
            shop,
            handle,
            scope=scope,
            revision=readout.revision,
            idempotency_key=readout.key,
            payment_method=readout.payment_method,
            address=None,  # the one on the cart, which the read-out's revision covers
        )

    async def view(self, shop: CheckoutShop, handle: str) -> CheckoutView:
        return self.with_address(handle, await shop.checkout_view(handle))

    async def change(
        self, shop: CheckoutShop, handle: str, op: CartOp, value: str, quantity: int = 0
    ) -> CheckoutView:
        if op == "set_quantity" and not 1 <= quantity <= 99:
            raise CommerceError("rejected", "quantity")
        view = await shop.change_cart(handle, op, value, quantity)
        logger.info("checkout.cart_changed", op=op, lines=len(view.lines))
        return self.with_address(handle, view)

    async def place(
        self,
        shop: CheckoutShop,
        handle: str,
        *,
        scope: Scope,
        revision: str,
        idempotency_key: str,
        payment_method: str,
        address: Address | None,
    ) -> PlaceResult:
        """`address`: the visitor's details to set first; None: the cart's own."""
        cart = _digest(handle)
        async with self._locks.setdefault(cart, asyncio.Lock()):
            seen = await self._claims.get(scope, cart, idempotency_key)
            if seen is not None:  # a repeat of this confirmation: its first outcome
                return PlaceResult(
                    status="placed" if seen.status == "placed" else "unknown", order=seen
                )
            if await self._claims.busy(scope, cart, datetime.now(UTC) - SETTLE):
                return PlaceResult(status="in_progress")
            if address is not None and address.email:
                await self.set_address(shop, handle, address)
            view = await self.view(shop, handle)
            address = address or view.address
            now = view.revision(payment_method)
            if now != revision:
                logger.info("checkout.stale_confirmation")
                return PlaceResult(status="stale", view=view, revision=now)
            if (
                not view.lines
                or not view.takes(address)
                or payment_method not in view.payment_methods
            ):
                return PlaceResult(status="incomplete", view=view, revision=now)
            pending = PlacedOrder(
                idempotency_key=idempotency_key,
                revision=revision,
                status="pending",
                at=datetime.now(UTC),
            )
            await self._claims.put(scope, cart, pending)
        try:  # outside the lock: a repeat meanwhile answers from the pending claim
            reply = await shop.place_order(handle, address, payment_method)
        except EffectOutcomeUnknown as error:
            await self._claims.put(
                scope, cart, pending.model_copy(update={"status": "failed", "detail": "unknown"})
            )
            logger.warning("checkout.order_unknown", error=str(error))
            return PlaceResult(status="unknown", detail="check your orders before trying again")
        except CommerceError as error:
            await self._claims.drop(scope, cart, idempotency_key)  # nothing placed: may retry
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
        await self._claims.put(scope, cart, order)
        self._addresses.pop(cart, None)
        self._shown.pop(cart, None)
        logger.info(
            "checkout.order_placed",
            order_id=order.order_id,
            total=order.total,
            payment=payment_method,
        )
        return PlaceResult(status="placed", order=order)


def _digest(handle: str) -> str:
    """Which cart, without keeping the token itself."""
    return hashlib.sha256(cart_id(handle).encode()).hexdigest()[:16]


def _bounded[T](table: OrderedDict[str, T], key: str, value: T, limit: int = 10_000) -> None:
    table[key] = value
    table.move_to_end(key)
    while len(table) > limit:
        table.popitem(last=False)
