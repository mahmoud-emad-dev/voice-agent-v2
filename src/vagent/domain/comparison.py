"""Shared vocabulary for comparisons, including bounded browser context."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vagent.domain.catalog import StockStatus

ComparisonId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,40}$")]
Criterion = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_]{0,63}$")]
ComparisonSKU = Annotated[str, Field(pattern=r"^[A-Z0-9_-]{1,40}$")]
Presentation = Literal["quick", "guided", "full", "needs", "article"]
MAX_CRITERIA = 32


class ComparisonState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    comparison_id: ComparisonId
    product_ids: list[ComparisonSKU] = Field(min_length=2, max_length=4)
    criteria: list[Criterion] = Field(min_length=1, max_length=MAX_CRITERIA)
    presentation: Presentation

    @model_validator(mode="after")
    def unique_targets(self) -> Self:
        if len(set(self.product_ids)) != len(self.product_ids):
            raise ValueError("comparison products must be distinct")
        if len(set(self.criteria)) != len(self.criteria):
            raise ValueError("comparison criteria must be distinct")
        return self


class ComparisonProduct(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    product_id: ComparisonSKU
    name: str
    price: float | None = Field(ge=0)
    currency: str
    image: str | None
    stock_status: StockStatus | None


class ComparisonRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    criterion: Criterion
    label: str | None = None
    label_ar: str | None = None
    values: list[str | None] = Field(min_length=2, max_length=4)


class Comparison(ComparisonState):
    focus_policy: Literal["speech_cues"] = "speech_cues"
    products: list[ComparisonProduct] = Field(min_length=2, max_length=4)
    rows: list[ComparisonRow] = Field(min_length=1, max_length=MAX_CRITERIA)
    article_url: str | None = Field(default=None, pattern=r"^#vs/[a-z0-9-]{1,120}$")
    native_url: str | None = Field(default=None, pattern=r"^#compare/[A-Z0-9_,\-]+$")
    terms_verified: bool | None = None

    @model_validator(mode="after")
    def matching_columns(self) -> Self:
        if [p.product_id for p in self.products] != self.product_ids:
            raise ValueError("comparison cards must match the requested SKUs in order")
        if [r.criterion for r in self.rows] != self.criteria or any(
            len(r.values) != len(self.product_ids) for r in self.rows
        ):
            raise ValueError("comparison rows must match the requested criteria and product count")
        if self.native_url is not None and (
            len(self.product_ids) > 3 or self.native_url != "#compare/" + ",".join(self.product_ids)
        ):
            raise ValueError("native comparison URL must preserve all SKUs in order")
        return self


class ComparisonTarget(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    comparison_id: ComparisonId


class ComparisonFilter(ComparisonTarget):
    # True: only the rows whose values differ (the widget's "differences only"); False: all.
    differences_only: bool = True


class ComparisonFocus(ComparisonTarget):
    criterion: Criterion | None = None
    product_id: ComparisonSKU | None = None

    @model_validator(mode="after")
    def one_target(self) -> Self:
        if (self.criterion is None) == (self.product_id is None):
            raise ValueError("supply exactly one criterion or product_id")
        return self
