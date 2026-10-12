"""DomainEvents: facts the application verified during a turn.

A tool handler emits them from a service result it trusts (never from model text or the
browser). They are the only input of the InteractionDispatcher, so every UI change the
agent causes traces back to one of these.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Event(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SearchFilters(BaseModel):
    """A catalog search as the storefront's own filters can show it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str | None = None
    category: str | None = None
    brand: str | None = None  # slug
    color: str | None = None
    min_price: float | None = None
    max_price: float | None = None
    in_stock: bool | None = None
    use: str | None = None  # a fixture tag
    sort: str | None = None


class ProductsFound(_Event):
    kind: Literal["products_found"] = "products_found"
    search: SearchFilters
    product_ids: list[str]  # the returned products, in result order
    total: int


class ProductViewed(_Event):
    kind: Literal["product_viewed"] = "product_viewed"
    product_id: str


class CartViewed(_Event):
    kind: Literal["cart_viewed"] = "cart_viewed"
    count: int


class PolicyViewed(_Event):
    kind: Literal["policy_viewed"] = "policy_viewed"
    topic: str


DomainEvent = Annotated[
    ProductsFound | ProductViewed | CartViewed | PolicyViewed, Field(discriminator="kind")
]
