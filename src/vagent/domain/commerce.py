"""Commerce facts from the shop's own backend: live offers, the shopper's cart, orders.

The shop's backend (WooCommerce, or the fixture that stands in for one) is the authority
for everything volatile: price, sale, stock, purchasability, what is in the shopper's cart
and what an order contains. The local catalog is a synchronized copy for search; before the
agent states a price or stock level, or acts on one, it asks the backend again.

Items are addressed by the backend's own ids (ItemRef), never by names or model text.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# unavailable: network failure, timeout before the request was sent, 5xx or 429: the call
# may work later. unauthorized: the backend refused our credentials (configuration).
# not_found: no such product, variation or order. invalid_item: it exists but cannot be
# bought as asked (a variation that does not exist, a product not for sale). out_of_stock:
# none, or fewer than asked. rejected: any other refusal. malformed: an answer we could not
# read.
CommerceErrorKind = Literal[
    "unavailable",
    "unauthorized",
    "not_found",
    "invalid_item",
    "out_of_stock",
    "rejected",
    "malformed",
]


class CommerceError(Exception):
    """The backend definitely did not do what was asked (or could not be read)."""

    def __init__(self, kind: CommerceErrorKind, detail: str, *, status: int | None = None) -> None:
        super().__init__(f"{kind}: {detail}")
        self.kind: CommerceErrorKind = kind
        self.detail = detail
        self.status = status


class EffectOutcomeUnknown(Exception):
    """An effect request was sent but no answer came (timeout, dropped connection): the
    backend may or may not have applied it. Never retried blindly: the caller reads the
    backend's state and reconciles."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ItemRef(_Frozen):
    """A purchasable item in the backend: a product, or one variation of it."""

    product: str  # the backend's product id
    variation: str | None = None  # the backend's variation id, for a variable product


StockStatus = Literal["instock", "outofstock", "onbackorder"]


class LiveOffer(_Frozen):
    """An item's terms right now, as the backend would sell it."""

    ref: ItemRef
    price: float = Field(ge=0)
    regular_price: float = Field(ge=0)
    stock_status: StockStatus
    purchasable: bool
    # The most one cart may take (stock left, or a store limit); None: no limit.
    max_quantity: int | None = Field(default=None, ge=0)

    @property
    def available(self) -> bool:
        return self.purchasable and self.stock_status != "outofstock"


class ProviderCartLine(_Frozen):
    key: str  # the backend's id of the line in this cart
    ref: ItemRef
    sku: str | None
    name: str
    options: dict[str, str] = {}
    quantity: int = Field(ge=0)
    unit_price: float = Field(ge=0)


class ProviderCart(_Frozen):
    """The shopper's cart in the backend, as last read."""

    # The handle that names this cart in the backend (WooCommerce: the Store API
    # Cart-Token). A bearer credential for this one cart: never logged or traced. The
    # backend may re-issue it (Woo signs a new token each second); use the latest one.
    handle: str = Field(repr=False)
    # Which cart this is, stable across re-issued handles (Woo: the cart session id inside
    # the token). Two reads are of the same cart when their ids are equal, never compare
    # handles. Not a credential on its own, but kept out of logs too.
    cart_id: str = Field(repr=False)
    # False when the handle asked for named no cart the backend knows: this is a new, empty
    # cart (the shopper's earlier cart is gone).
    continued: bool = True
    lines: tuple[ProviderCartLine, ...] = ()
    subtotal: float = Field(default=0, ge=0)
    currency: str | None = None

    def quantity_of(self, ref: ItemRef) -> int:
        return sum(line.quantity for line in self.lines if line.ref == ref)

    @property
    def count(self) -> int:
        return sum(line.quantity for line in self.lines)


class OrderProof(_Frozen):
    """What a shopper presents to read their own order: the order number with the order key
    and billing email the shop gave them (WooCommerce's own guest proof). Never logged."""

    order_id: int = Field(ge=1)
    order_key: str = Field(pattern=r"^wc_order_[A-Za-z0-9]{6,40}$", repr=False)
    email: str = Field(min_length=3, max_length=200, repr=False)


class OrderItem(_Frozen):
    name: str
    quantity: int


class OrderView(_Frozen):
    """An order as its shopper may read it: no addresses, payment or contact details."""

    order_id: int
    status: str
    items: tuple[OrderItem, ...]
    total: float
    currency: str | None
    # When the shop marked it completed (delivered); None: not completed, or not reported.
    completed_at: datetime | None = None


ReturnReason = Literal["damaged", "wrong_item", "not_as_described", "changed_mind", "other"]


class ReturnReceipt(_Frozen):
    """A return the shop has recorded for an order line. `reference` is the caller's own id
    for the request (one workflow): the shop keeps it, so a request whose answer was lost
    can be found again instead of sent twice."""

    return_id: str
    reference: str
    order_id: int
    item: str
    quantity: int
    reason: ReturnReason


# ---- the synchronized catalog -------------------------------------------------------------
# What the catalog sync copies from the backend into the local read model (PostgreSQL), in
# the backend's own words (option names as the shop writes them). Price and stock here are
# snapshots for filtering and display only: answers and effects ask the backend again.


class SyncedVariant(_Frozen):
    external_id: str
    sku: str | None
    options: dict[str, str]  # axis name -> option name, e.g. {"Color": "Black / أسود"}
    price: float = Field(ge=0)
    regular_price: float = Field(ge=0)
    stock_status: StockStatus
    stock_quantity: int | None
    active: bool = True  # published and for sale


class SyncedProduct(_Frozen):
    external_id: str
    sku: str | None
    slug: str
    name: str
    kind: str  # simple, variable, ... (the backend's product type)
    active: bool  # published, visible in the catalog: eligible for search and offers
    categories: tuple[str, ...]  # category slugs, most specific first
    brands: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    options: dict[str, tuple[str, ...]] = {}  # variation axes and their option names
    description: str = ""  # plain text (markup removed)
    short_description: str = ""
    permalink: str | None = None
    image: str | None = None
    price: float = Field(default=0, ge=0)
    regular_price: float = Field(default=0, ge=0)
    stock_status: StockStatus = "instock"
    stock_quantity: int | None = None
    featured: bool = False
    rating: float = 0
    rating_count: int = 0
    created: str = ""  # ISO date
    modified: str  # the backend's last modification (UTC, ISO), the sync cursor's unit
    variants: tuple[SyncedVariant, ...] = ()


class SyncedCategory(_Frozen):
    external_id: str
    slug: str
    name: str
    parent: str | None  # parent slug
