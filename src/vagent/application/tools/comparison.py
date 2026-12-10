"""Semantic comparison tools: resolve facts once and emit only verified targets."""

import re
from collections.abc import Sequence
from typing import Any, Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vagent.application.interaction import mentioned
from vagent.application.page_context import SALIENT_TURNS
from vagent.application.retrieval.query import ProductFilters
from vagent.application.services.catalog import CatalogError
from vagent.application.services.comparison import criterion_key, resolve_comparison
from vagent.application.tools.price_words import price_words
from vagent.application.tools.spec import ToolContext, ToolOutput, ToolRegistry, ToolSpec
from vagent.domain.comparison import (
    Comparison,
    ComparisonFilter,
    ComparisonFocus,
    ComparisonProduct,
    ComparisonTarget,
    Presentation,
)
from vagent.domain.events import (
    ComparisonFiltered,
    ComparisonFocused,
    ComparisonMoved,
    ComparisonShown,
)


class ReviewAdviceBrief(BaseModel):
    product_id: str
    when: str
    tradeoff: str


class ReviewNotes(BaseModel):
    basis: str = (
        "What reviewers found (opinion, with its source), not a specification: say "
        '"reviewers found" or name the source; never state it as a fact about the product.'
    )
    researched: str
    sources: list[str]
    advice: list[ReviewAdviceBrief] = []
    faq: list[dict[str, str]] = []
    ask_first: str | None = None
    avoid: str | None = None


class CompareResult(Comparison):
    review: ReviewNotes | None = None
    # Each price and the difference, worked out here: a model told the lower price as if it
    # were the difference ("3,699 less").
    price_words: str | None = None
    note: str | None = None


def _price_words(products: Sequence[ComparisonProduct], lang: Literal["ar", "en"]) -> str | None:
    if len(products) != 2 or any(p.price is None for p in products):
        return None
    low, high = sorted(products, key=lambda p: p.price or 0)
    said = "; ".join(f"{p.name} costs {price_words(p.price or 0, lang)}" for p in products)
    if low.price == high.price:
        return f"{said}: the same price"
    return (
        f"{said}: {low.name} is {price_words((high.price or 0) - (low.price or 0), lang)} cheaper"
    )


class _Unclear(Exception):
    """A name that is not exact, with the closest products the shop sells."""

    def __init__(self, near: list[str]) -> None:
        self.near = near


async def _resolve_all(ctx: ToolContext, items: list[str]) -> list[str]:
    """Every item resolved, or one refusal that also names the products found: told only
    about the name it could not match, the model said the shop lacked the one it matched."""
    assert ctx.catalog is not None
    catalog = ctx.catalog
    resolved: list[str | list[str]] = []
    for item in items:
        try:
            resolved.append(await _resolve(ctx, item))
        except _Unclear as error:
            resolved.append(error.near)
    # "Bose Ultra 2nd Gen" beside the Sony WH-1000XM6: of the closest products, the only one
    # of the same kind as every product named exactly is what they mean, not the earbuds.
    kinds = [catalog.get(i).category for i in resolved if isinstance(i, str) and catalog.find(i)]
    ids: list[str] = []
    unclear: list[str] = []
    for item, entry in zip(items, resolved, strict=True):
        if isinstance(entry, str):
            ids.append(entry)
            continue
        same = [i for i in entry if kinds and all(k == catalog.get(i).category for k in kinds)]
        if len(same) == 1:
            ids.append(same[0])
            continue
        names = "; ".join(f"{i} {catalog.get(i).name.en}" for i in entry)
        unclear.append(
            f"{item.strip()!r} is not an exact product name, but the shop sells: {names}. "
            "If one plainly is what they named, call again with its id; otherwise ask which."
        )
    if not unclear:
        return ids
    found = [f"{i} {p.name.en}" for i in ids if (p := catalog.find(i))]
    sold = f" Found and sold: {'; '.join(found)}." if found else ""
    raise CatalogError("unknown_product", " ".join(unclear) + sold)


async def _resolve(ctx: ToolContext, item: str) -> str:
    """A SKU, or the one product an exact name means. Comparing by name spares the model a
    search per product, whose listings would crowd out the pair being compared."""
    assert ctx.catalog is not None
    if found := ctx.catalog.find(item):
        return found.id
    named = ctx.catalog.named_in(item)
    if named:  # "... Headphones (2nd Gen)" also contains "... Headphones": the longest name
        longest = max(len(p.name.en) for p in named)
        named = [p for p in named if len(p.name.en) == longest]
    matches = {p.id for p in named or ctx.catalog.name_part(item) or ctx.catalog.spoken(item)}
    if len(matches) == 1:
        return matches.pop()
    if matches:
        raise _Unclear(sorted(matches))
    if ctx.retrieval and " " in item.strip():  # words, not a SKU
        # Not an exact name ("Bose QC Ultra الجيل الثاني"): the closest products, never one
        # substituted silently.
        near = await ctx.retrieval.products.retrieve(item, ProductFilters(), limit=3)
        if close := [h.id for h in near.hits if ctx.catalog.find(h.id)]:
            raise _Unclear(close)
    return item  # not a name: the comparison reports the unknown SKU


def _review_notes(ctx: ToolContext, ids: list[str]) -> tuple[Any, ReviewNotes | None]:
    found = ctx.reviews.pair(ids) if ctx.reviews else None
    if found is None:
        return None, None
    pair, lang = found[0], ctx.lang
    return found, ReviewNotes(
        researched=pair.researched.isoformat(),
        sources=[s.title for s in pair.sources],
        advice=[
            ReviewAdviceBrief(
                product_id=a.sku, when=a.when.get(lang), tradeoff=a.tradeoff.get(lang)
            )
            for a in pair.advice
        ],
        faq=[{"q": f.q.get(lang), "a": f.a.get(lang)} for f in pair.faq],
        ask_first=pair.ask_first.get(lang) if pair.ask_first else None,
        avoid=pair.avoid,
    )


class CompareProductsArgs(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    product_ids: str | None = Field(
        default=None,
        max_length=400,
        description=(
            "Two to four products, comma-separated in order: verified SKUs, or the exact "
            "product names the visitor said (no search needed to find their SKUs)."
        ),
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
        ids = await _resolve_all(ctx, args.product_ids.split(","))
        _check_ordinal_past_recommendation(ctx, ids)
        _check_unrelated_unnamed(ctx, ids)
    review, notes = _review_notes(ctx, ids)
    # Asked to compare the products already compared on screen ("bring it back" after it
    # stepped aside for the chat, or a "next" the model took for a new request): the open
    # comparison is shown again under its own id, so the widget resumes it on its row
    # instead of resetting or replacing it.
    page = ctx.session.page
    open_one = page.comparison if page else None
    if open_one is not None and set(open_one.product_ids) != set(ids):
        open_one = None
    comparison = await resolve_comparison(
        ctx.catalog,
        ids,
        open_one.criteria if open_one else args.criteria.split(","),
        open_one.presentation if open_one else args.presentation,
        comparison_id=open_one.comparison_id if open_one else "CMP-" + uuid4().hex,
        lang=ctx.lang,
        commerce=ctx.commerce,
        storefront=ctx.storefront,
        review=review,
    )
    if args.max_price is not None and any(
        p.price is None or p.price > args.max_price for p in comparison.products
    ):
        raise CatalogError(
            "bad_price_range", "Not all products have a known price within this budget"
        )
    if open_one is not None:
        note = (
            "This comparison was already open; it is shown again where it was. To move through "
            "it use next_comparison_criterion or previous_comparison_criterion; to close it "
            "close_comparison."
        )
        words = _price_words(comparison.products, ctx.lang)
        result = CompareResult(
            **comparison.model_dump(), review=notes, price_words=words, note=note
        )
        return ToolOutput(result, (ComparisonShown(comparison=comparison),))
    words = _price_words(comparison.products, ctx.lang)
    result = CompareResult(**comparison.model_dump(), review=notes, price_words=words)
    return ToolOutput(result, (ComparisonShown(comparison=comparison),))


# "The second" or "the third" in the visitor's words (Arabic with or without the article).
_PAST_FIRST = re.compile(
    r"\b(second|2nd|third|3rd)\b|(ال)?(ثاني|تاني|ثالث|تالت)(ة|\u0647)?(?!\w)", re.IGNORECASE
)


def _check_ordinal_past_recommendation(ctx: ToolContext, ids: list[str]) -> None:
    """ "Compare the first and the second" after one recommended product: the second is not
    in the agent's own list, so the model took one from the page listing or a search's other
    cards (incense burners next to a recommended perfume). Refused, so it asks which one;
    products the visitor named in this message, or the agent recommended, always pass."""
    recent = ctx.session.recommendation
    if recent is None or len(recent.product_ids) >= 2 or not _PAST_FIRST.search(ctx.message):
        return
    assert ctx.catalog is not None
    named = set(mentioned(ctx.message, [ctx.catalog.find(i) for i in ids], ctx.catalog))
    extra = [i for i in ids if i not in recent.product_ids and i not in named]
    if extra:
        only = ctx.catalog.find(recent.product_ids[0])
        raise CatalogError(
            "unknown_product",
            f"You recommended only {only.name.en if only else recent.product_ids[0]}: "
            "the visitor's ordinal is not in your list. Ask which product they mean; "
            "do not take one from the page or the search cards.",
        )


def _check_unrelated_unnamed(ctx: ToolContext, ids: list[str]) -> None:
    """Products of different kinds (headphones and a camera) that the visitor never named and
    the agent did not recommend: the model picked them itself, e.g. from the page after the
    turn that named the pair was lost ("Which one is better for travel?" with nothing before
    it). Refused, so it asks which products to compare. Named or recommended ones pass, so an
    asked-for cross-kind comparison still works."""
    assert ctx.catalog is not None
    products = [ctx.catalog.find(i) for i in ids]
    if len({ctx.catalog.department(p) for p in products if p is not None}) < 2:
        return
    said = " ".join([*(m.content for m in ctx.session.messages if m.role == "user"), ctx.message])
    named = set(mentioned(said, products, ctx.catalog))
    recent = ctx.session.recommendation
    recommended = set(recent.product_ids) if recent else set()
    if any(i not in named and i not in recommended for i in ids):
        raise CatalogError(
            "unknown_product",
            "These are different kinds of product and the visitor named neither them nor a "
            "pair: ask which products they want compared; do not pick them from the page.",
        )


class ComparisonRequested(BaseModel):
    requested: str
    comparison_id: str
    note: str = "Requested only; the browser verifies the outcome."


def _control(action: str, args: type[ComparisonTarget], description: str) -> ToolSpec:
    async def request(target: ComparisonTarget, ctx: ToolContext) -> ToolOutput:
        page = ctx.session.page
        current = page.comparison if page else None
        if current is None:
            raise CatalogError("unknown_section", "No comparison is open on the screen")
        # One comparison is on screen: "next" means that one, whatever id the model sent (it
        # sent the id of one it had just opened again, and the step was refused).
        target = target.model_copy(update={"comparison_id": current.comparison_id})
        if isinstance(target, ComparisonFilter):
            return ToolOutput(
                ComparisonRequested(requested=action, comparison_id=target.comparison_id),
                (ComparisonFiltered(target=target),),
            )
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
            shop_timeout_s=3.0,  # it reads the live offers
        ),
        _control(
            "focus_criterion",
            ComparisonFocus,
            "Focus one exact criterion key or one canonical product SKU in the open comparison.",
        ),
        _control(
            "next_comparison_criterion", ComparisonTarget, "Advance the open comparison one row."
        ),
        _control(
            "previous_comparison_criterion",
            ComparisonTarget,
            "Step the open comparison back one row.",
        ),
        _control(
            "filter_comparison",
            ComparisonFilter,
            "Show only the rows where the products differ in the open comparison "
            "(differences_only false: all rows again).",
        ),
        _control("close_comparison", ComparisonTarget, "Close the open comparison on request."),
    )
)
