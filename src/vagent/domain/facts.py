"""Stable product attributes in one shape: what is stated, in which unit, by which source.

Price and stock are never here: they change, and only the shop's live answer states them.
A field a product has no fact for is unknown, which is not the same as "no".
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from vagent.domain.catalog import Localized

# "manufacturer": the product's published specification; "catalog": the shop's own text.
FactSource = Literal["manufacturer", "catalog"]


class ProductFact(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str  # normalized name: "battery_life", "notes_base"
    label: Localized  # as published
    text: Localized  # the value as published, in both languages
    number: float | None = None  # the value in `unit`, comparable between products
    unit: str | None = None
    conditions: str | None = None  # "ANC on", "with case": numbers compare only under the same


class ProductFacts(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source: FactSource
    source_url: str | None = None
    content_hash: str
    suits: Localized | None = None  # who the shop's page says it is for: advice, not a spec
    facts: list[ProductFact]


class FactBook(BaseModel):
    """One site's facts by product id; `revision` changes whenever any fact does."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    site: str
    revision: str
    products: dict[str, ProductFacts]
