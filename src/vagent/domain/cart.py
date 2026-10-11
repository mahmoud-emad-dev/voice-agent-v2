"""The visitor's cart in the agent's own (fake) shop backend, per session.

P3 has no real commerce backend: the cart lives with the application session and is
changed only by a confirmed effect (a visitor's explicit click, see application/cart),
never by a model's tool call. The host page's own cart mirrors it after that click.
"""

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
