"""The guided checkout: a view of the shop's own cart and the order placed from it.

The shop (WooCommerce) owns the cart, prices, discounts, shipping, payment options and the
order; nothing here is a second cart. A view carries a revision, a digest of every detail the
customer confirms (lines, prices, discounts, address, delivery, payment, total): an order is
placed only against the revision the customer saw, so any consequential change in between
makes the confirmation stale.
"""

import base64
import hashlib
import json
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# How long placing an order may take at the shop (payment, stock and email hooks run then);
# under a store's usual 60 s read limit. The spoken confirmation waits a little longer.
PLACE_ORDER_S = 45.0


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CheckoutLine(_Frozen):
    key: str  # the shop's cart line id: what an edit names
    product_id: str
    name: str
    options: dict[str, str] = {}
    quantity: int
    unit_price: float
    line_total: float
    image: str | None = None
    sku: str | None = None  # the shop's own code for the line's product or variant


class Coupon(_Frozen):
    code: str
    discount: float


class ShippingRate(_Frozen):
    package_id: int
    rate_id: str
    name: str
    price: float
    selected: bool
    # The shop's own words for the rate, when it fills them ("2-4 working days"); empty:
    # nothing is shown. Never estimated here.
    description: str = ""
    delivery_time: str = ""


class Address(_Frozen):
    first_name: str = Field(default="", max_length=80)
    last_name: str = Field(default="", max_length=80)
    email: str = Field(default="", max_length=120)
    phone: str = Field(default="", max_length=40)
    address_1: str = Field(default="", max_length=160)
    city: str = Field(default="", max_length=80)
    postcode: str = Field(default="", max_length=20)
    country: str = Field(default="SA", max_length=2)

    @property
    def complete(self) -> bool:
        return all(
            (self.first_name, self.last_name, self.email, self.phone, self.address_1, self.city)
        )


class Totals(_Frozen):
    items: float
    discount: float
    shipping: float | None
    tax: float
    total: float
    currency: str | None


class CheckoutView(_Frozen):
    lines: tuple[CheckoutLine, ...]
    coupons: tuple[Coupon, ...]
    totals: Totals
    shipping_rates: tuple[ShippingRate, ...]
    payment_methods: tuple[str, ...]
    address: Address
    needs_shipping: bool
    # Whether the store requires a postcode for this address's country (its own address
    # rules; Saudi stores do by WooCommerce's default). True when unknown: an extra field
    # costs a line, a hidden required one refuses the order.
    needs_postcode: bool = True
    errors: tuple[str, ...] = ()

    def takes(self, address: Address) -> bool:
        """Whether the store would accept this address for an order."""
        return address.complete and bool(address.postcode.strip() or not self.needs_postcode)

    def revision(self, payment_method: str) -> str:
        """A digest of what the customer confirms; it changes with any consequential detail."""
        data = self.model_dump(exclude={"errors"}) | {"payment_method": payment_method}
        raw = json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
        return hashlib.sha256(raw).hexdigest()[:16]


CartOp = Literal["set_quantity", "remove", "apply_coupon", "remove_coupon"]


class PlacedOrder(_Frozen):
    """An order placed (or being placed) for one confirmation key; at most one per key."""

    idempotency_key: str
    revision: str
    status: Literal["pending", "placed", "failed"]
    order_id: str | None = None
    total: float | None = None
    currency: str | None = None
    payment_method: str | None = None
    detail: str | None = None
    at: datetime | None = None  # when the claim was made


def cart_id(token: str) -> str:
    """The cart a Cart-Token names: the session id in its claims (Woo signs a JWT whose
    `user_id` is the cart session, re-issued with a new `iat` each second). Read without
    checking the signature: only to tell carts apart, never to trust anything. A token that
    is not a JWT names itself."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return str(claims["user_id"])
    except IndexError, ValueError, KeyError, TypeError:
        return token
