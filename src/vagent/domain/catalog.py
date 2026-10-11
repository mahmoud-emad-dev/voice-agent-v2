"""Shop data the agent may state as fact: products, variants and policies of one site.

In P3 it comes from a fixture snapshot of the demo store (`fixtures/<site>/`); later phases
read it from the shop. It is authoritative inside the application: a price or stock level
seen in the browser is only a description of the page, never a substitute for these values.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

StockStatus = Literal["instock", "outofstock", "onbackorder"]


class Localized(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    en: str
    ar: str

    def get(self, lang: str) -> str:
        return self.ar if lang == "ar" else self.en


class Category(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: str
    parent: str | None
    name: Localized


class Brand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: str
    name: str


class Color(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: str
    name: Localized


class Variant(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    sku: str
    options: dict[str, str]  # e.g. {"color": "black", "storage": "256"}
    price: float
    regular_price: float
    stock_status: StockStatus
    stock_quantity: int | None  # None: not tracked (pre-order)


class Product(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str  # the store's SKU: stable across store rebuilds and the same in the browser
    slug: str
    name: Localized
    brand: str
    category: str
    price: float  # lowest current price over the variants (SAR, VAT included)
    price_max: float
    regular_price: float
    stock_status: StockStatus
    stock_quantity: int | None
    colors: list[str]
    options: dict[str, list[str]]  # variation axes and their values
    variants: list[Variant]
    short: Localized
    features: list[str]
    key_specs: list[str]
    specs: dict[str, str]
    compat: list[str]
    # Curated fixture metadata for intent words (budget, premium, gaming...), not retrieval.
    fixture_tags: list[str]
    rating: float
    rating_count: int
    rank: int  # the store's showcase order, used by its default ("featured") sort
    featured: bool
    date: str
    warranty_months: int
    shipping_class: str
    image: str | None  # relative to the storefront's base URL

    @property
    def in_stock(self) -> bool:
        return self.stock_status != "outofstock"

    @property
    def on_sale(self) -> bool:
        return self.price < self.regular_price


class Catalog(BaseModel):
    """One site's catalog snapshot (fixture schema 1)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_: Literal[1] = Field(alias="schema")
    snapshot: str
    currency: str
    prices_include_vat: bool
    notice: str
    categories: list[Category]
    brands: list[Brand]
    colors: list[Color]
    products: list[Product]


class PolicySection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    h: Localized
    p: Localized


class Policy(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    title: Localized
    summary: Localized
    sections: list[PolicySection]


class PolicyBook(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_: Literal[1] = Field(alias="schema")
    policies: list[Policy]

    def get(self, policy_id: str) -> Policy | None:
        return next((p for p in self.policies if p.id == policy_id), None)
