"""The visitor's cart in the agent's own (fake) shop backend, per session.

P3 has no real commerce backend: the cart lives with the application session and is
changed only by a confirmed effect (a visitor's explicit click, see application/cart),
never by a model's tool call. The host page's own cart mirrors it after that click.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CartLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    product_id: str
    sku: str  # the variant's SKU, or the product id when it has no variants
    name: str
    options: dict[str, str] = {}
    quantity: int = Field(ge=1)
    unit_price: float = Field(ge=0)


class Cart(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[CartLine, ...] = ()

    @property
    def count(self) -> int:
        return sum(line.quantity for line in self.lines)

    @property
    def subtotal(self) -> float:
        return round(sum(line.quantity * line.unit_price for line in self.lines), 2)


class CartProposal(BaseModel):
    """An exact cart line the agent offered: what one confirm click would add.

    Its terms come from the catalog, not from the model. It is confirmed at most once; the
    confirmation revalidates it against the catalog first.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    proposal_id: str
    line: CartLine
    created_at: datetime
    # The visitor's words of the turn that offered it: a spoken "yes" must be a later turn.
    asked_in: str = ""
    # Set once by the first accepted confirmation; a repeat gets the same outcome.
    confirmed_with: str | None = None
    # Commerce sites: the effect in the shop's cart. pending: sent (or about to be);
    # applied: seen in the cart; unknown: sent without an answer and not seen yet.
    effect: Literal["pending", "applied", "unknown"] | None = None
    effect_at: datetime | None = None
    # The item's quantity in the shop cart just before the effect, and which cart (a digest
    # of its token, never the token): what reconciliation compares the cart with.
    baseline: int | None = None
    cart_ref: str | None = None


ConfirmStatus = Literal[
    "added",  # the line was added now
    "already_added",  # a repeat of an accepted confirmation: nothing changed
    "changed",  # price or availability changed since the offer: nothing added
    "expired",  # the offer is too old or unknown in this session: nothing added
    # Commerce sites only:
    "refused",  # the shop refused the line (detail: why): nothing added
    "cart_expired",  # the shopper's shop cart is gone or was not sent: nothing added
    "unknown",  # sent, but not seen in the cart yet: check the cart, or click again
    "in_progress",  # another click on this offer is being applied now
]


class CartConfirmResult(BaseModel):
    """What a confirm click did, for the widget: show it, and mirror an added line."""

    status: ConfirmStatus
    line: CartLine | None = None
    cart_count: int | None = None
    subtotal: float | None = None
    detail: str | None = None
