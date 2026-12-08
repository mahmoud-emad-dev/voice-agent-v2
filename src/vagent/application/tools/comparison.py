"""Semantic comparison tools: resolve facts once and emit only verified targets."""

from typing import Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vagent.application.page_context import SALIENT_TURNS
from vagent.application.services.catalog import CatalogError
from vagent.application.services.comparison import criterion_key, resolve_comparison
from vagent.application.tools.spec import ToolContext, ToolOutput, ToolRegistry, ToolSpec
from vagent.domain.comparison import ComparisonFocus, ComparisonTarget, Presentation
from vagent.domain.events import ComparisonFocused, ComparisonMoved, ComparisonShown


class CompareProductsArgs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    product_ids: str | None = Field(
        default=None,
        max_length=170,
        description="Two to four verified SKUs, comma-separated in order.",
    )
    first_two_recommendations: bool = Field(
        default=False,
        description="Use instead of product_ids for the first two recent recommendations.",
    )
    criteria: str = Field(
        max_length=500, description="Comma-separated comparison criteria, most important first."
    )
    presentation: Presentation = "guided"
    max_price: float | None = Field(
        default=None,
        ge=0,
        description="Apply a hard maximum price only when the visitor requires it.",
    )

    @model_validator(mode="after")
    def one_source(self) -> Self:
        if bool(self.product_ids) == self.first_two_recommendations:
            raise ValueError("supply either product_ids or first_two_recommendations")
        return self


async def compare_products(args: CompareProductsArgs, ctx: ToolContext) -> ToolOutput:
    assert ctx.catalog is not None
    if args.first_two_recommendations:
        recent = ctx.session.recommendation
        if (
            recent is None
            or len(recent.product_ids) < 2
            or (len(ctx.session.messages) - recent.at_message) // 2 > SALIENT_TURNS
        ):
            raise CatalogError(
                "unknown_product", "No recent recommendation pair; ask which products"
            )
        ids = list(recent.product_ids[:2])
    else:
        assert args.product_ids
        ids = args.product_ids.split(",")
    comparison = await resolve_comparison(
        ctx.catalog,
        ids,
        args.criteria.split(","),
        args.presentation,
        comparison_id="CMP-" + uuid4().hex,
        lang=ctx.lang,
        commerce=ctx.commerce,
        storefront=ctx.storefront,
    )
    if args.max_price is not None and any(
        p.price is None or p.price > args.max_price for p in comparison.products
    ):
        raise CatalogError(
            "bad_price_range", "Not all products have a known price within this budget"
        )
    return ToolOutput(comparison, (ComparisonShown(comparison=comparison),))


class ComparisonRequested(BaseModel):
    requested: str
    comparison_id: str
    note: str = "Requested only; the browser verifies the outcome."


def _control(action: str, args: type[ComparisonTarget], description: str) -> ToolSpec:
    async def request(target: ComparisonTarget, ctx: ToolContext) -> ToolOutput:
        page = ctx.session.page
        current = page.comparison if page else None
        if current is None or target.comparison_id != current.comparison_id:
            raise CatalogError("unknown_section", "Use the comparison ID of the open overlay")
        if isinstance(target, ComparisonFocus):
            criterion = criterion_key(target.criterion) if target.criterion else None
            if (criterion is not None and criterion not in current.criteria) or (
                target.product_id is not None and target.product_id not in current.product_ids
            ):
                raise CatalogError(
                    "unknown_section", "Use a criterion or SKU in the open comparison"
                )
            return ToolOutput(
                ComparisonRequested(requested=action, comparison_id=target.comparison_id),
                (ComparisonFocused(target=target.model_copy(update={"criterion": criterion})),),
            )
        return ToolOutput(
            ComparisonRequested(requested=action, comparison_id=target.comparison_id),
            (
                ComparisonMoved.model_validate(
                    {"action": action, "comparison_id": target.comparison_id}
                ),
            ),
        )

    return ToolSpec(action, description, args, "ui", "navigation", request, frozenset({"catalog"}))


COMPARISON_TOOLS = ToolRegistry(
    (
        ToolSpec(
            "compare_products",
            "Compare exact verified SKUs: ordered facts, unknown values, native article if any.",
            CompareProductsArgs,
            "ui",
            "navigation",
            compare_products,
            frozenset({"catalog"}),
            3.0,
        ),
        _control(
            "focus_criterion",
            ComparisonFocus,
            "Focus one exact criterion key or one canonical product SKU in the open comparison.",
        ),
        _control(
            "next_comparison_criterion", ComparisonTarget, "Advance the open comparison one row."
        ),
        _control("close_comparison", ComparisonTarget, "Close the open comparison on request."),
    )
)
