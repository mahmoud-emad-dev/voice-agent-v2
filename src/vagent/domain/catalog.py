"""Shop data the agent may state as fact: products, variants and policies of one site.

It comes from a fixture snapshot of the demo store (`fixtures/<site>/`); later phases read
it from the shop. It is authoritative inside the application: a price or stock level seen in
the browser is only a description of the page, never a substitute for these values.

Two kinds of product facts live here. Descriptive facts (names, brand, category, text,
specs, provenance) change rarely and may be copied into a search index. Live facts (price,
stock, variants' availability) stand in for the shop's live API: they are read from here
when a tool answers, and never from a search index (see application/retrieval).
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
    aliases: list[str] = []  # other words shoppers use for it (normalized Arabic)


class Brand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slug: str
    name: str
    aliases: list[str] = []  # other spellings shoppers use, e.g. Arabic "سامسونج"
    # Product lines that name the brand ("Galaxy": Samsung), for reading filters from text
    # only: unlike aliases they are not part of the indexed product text.
    lines: list[str] = []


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
    # The commerce backend's id of this variation (WooCommerce); None in a fixture catalog,
    # where the SKU addresses it.
    external_id: str | None = None


class Provenance(BaseModel):
    """Where a product's descriptive facts come from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str  # e.g. "wikipedia", "amazon-berkeley-objects"
    source_id: str  # the record's key in that source
    source_url: str | None
    licence: str | None  # of the photo and data reused from the source, when known


class Product(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str  # the store's SKU: stable across store rebuilds and the same in the browser
    slug: str
    name: Localized
    brand: str
    category: str  # the most specific one
    # Every category the shop files it under; empty in a fixture catalog (then `category`).
    categories: list[str] = []
    price: float  # lowest current price over the variants (SAR, VAT included)
    price_max: float
    regular_price: float
    stock_status: StockStatus
    stock_quantity: int | None
    colors: list[str]
    options: dict[str, list[str]]  # variation axes and their values
    variants: list[Variant]
    short: Localized
    description: Localized
    features: list[str]
    key_specs: list[str]
    # What a buyer must hear before choosing it ("no Google apps"): for the assistant only.
    must_know: str | None = None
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
    # Other names shoppers use for this product (Arabic spellings of its model names).
    aliases: list[str]
    provenance: Provenance
    # The commerce backend's product id (WooCommerce); None in a fixture catalog.
    external_id: str | None = None

    @property
    def in_stock(self) -> bool:
        return self.stock_status != "outofstock"

    @property
    def on_sale(self) -> bool:
        return self.price < self.regular_price


class Catalog(BaseModel):
    """One site's catalog snapshot (fixture schema 2)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_: Literal[2] = Field(alias="schema")
    source: str  # the export this snapshot was built from
    snapshot: str  # date of the export
    version: str  # hash of the product data: changes whenever any product changes
    currency: str
    prices_include_vat: bool
    notice: str
    categories: list[Category]
    brands: list[Brand]
    colors: list[Color]
    words: dict[str, str] = {}  # other spellings of words in product names
    other_brands: list[str] = []  # known brands the shop does not sell (any spelling)
    other_categories: list[str] = []  # kinds of product the shop does not sell (any spelling)
    products: list[Product]


class BrandWords(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    aliases: list[str] = []
    lines: list[str] = []


class CategoryWords(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ar: str | None = None  # the category's Arabic name, when the shop's name is English only
    aliases: list[str] = []


class ProductWords(BaseModel):
    """What the site says about a product, instead of the shop's own text."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    short: Localized
    description: Localized
    must_know: str | None = Field(default=None, max_length=160)  # see Product.must_know


class Vocabulary(BaseModel):
    """The words shoppers use for a commerce site's brands and categories, and what it does
    not sell: a synchronized catalog carries only the shop's own names, so Arabic names,
    Arabic spellings of brands and "we don't sell that" come from the site's data. Keyed by
    the shop's slugs; slugs the shop does not have are ignored."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    brands: dict[str, BrandWords] = {}
    # Other spellings of words in product names: {"qc": "quietcomfort"}.
    words: dict[str, str] = {}
    categories: dict[str, CategoryWords] = {}
    # By product id, for products the shop describes thinly or in one language only.
    products: dict[str, ProductWords] = {}
    other_brands: list[str] = []
    other_categories: list[str] = []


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


class FaqEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    topic: str
    q: Localized
    a: Localized


class PolicyBook(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_: Literal[2] = Field(alias="schema")
    source: str
    effective: str  # date the shop's texts were taken; a change makes a new version
    policies: list[Policy]
    faq: list[FaqEntry]

    def get(self, policy_id: str) -> Policy | None:
        return next((p for p in self.policies if p.id == policy_id), None)
