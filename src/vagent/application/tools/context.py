"""get_context: the shop's index, the visitor's current state and the skill texts, on demand.

Offered on the compact surface only (tools/surface.py). It reads what the application already
holds, under a fixed key; there is no path, no query language and nothing private: checkout
fields appear by name only (domain/page.py), and tokens and visitor ids never.
"""

from collections import Counter
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from vagent.application.services.catalog import CatalogError, CatalogService
from vagent.application.tools.spec import ToolContext, ToolOutput, ToolRegistry, ToolSpec
from vagent.domain.catalog import Product

ContextKind = Literal["category_index", "brand_index", "current_state", "capabilities", "skill"]
MAX_ROWS = 60  # rows of an index
MAX_SKILL_CHARS = 4000


class GetContextArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: ContextKind = Field(
        json_schema_extra={"vocab": "context_kind"},
        description=(
            "category_index: the shop's sections with product counts, or one section in detail; "
            "brand_index: brands with counts; current_state: what is on screen, last recommended "
            "and in the cart; capabilities: what you can do for them here; skill: how to handle "
            "a kind of conversation (without key: the list)."
        ),
    )
    key: str | None = Field(
        default=None,
        max_length=60,
        description="category_index, brand_index: a section to look inside. skill: its id.",
    )


class ContextResult(BaseModel):
    kind: ContextKind
    version: str | None = None  # the catalog's or the skill's
    total: int | None = None  # rows there are, when `data` holds only the first of them
    data: dict[str, Any]
    note: str | None = None


def _section(catalog: CatalogService, key: str | None) -> tuple[str | None, list[Product]]:
    products = catalog.catalog.products
    if key is None:
        return None, list(products)
    slug = catalog.category_slug(key) or (key if key in catalog.category_slugs() else None)
    if slug is None:
        raise CatalogError("unknown_category", "no such section; category_index lists them")
    return slug, [p for p in products if catalog.in_category(p, slug)]


def _categories(catalog: CatalogService, key: str | None) -> tuple[int, dict[str, Any]]:
    slug, products = _section(catalog, key)
    if slug is None:
        tops = Counter(d for p in products if (d := catalog.department(p)))
        rows = {s: {"name": catalog.category_name(s), "products": n} for s, n in tops.most_common()}
        return len(rows), {"sections": dict(list(rows.items())[:MAX_ROWS])}
    inside = Counter(p.category for p in products if p.category != slug)
    prices = [p.price for p in products]
    return 1, {
        "section": slug,
        "products": len(products),
        "in_stock": sum(p.in_stock for p in products),
        "price_from": min(prices, default=None),
        "price_to": max(prices, default=None),
        "parts": dict(inside.most_common(MAX_ROWS)),
        "brands": _brand_rows(catalog, products)[1],
    }


def _brand_rows(catalog: CatalogService, products: list[Product]) -> tuple[int, dict[str, int]]:
    counts = Counter(catalog.brand_name(p.brand) for p in products if p.brand)
    return len(counts), dict(counts.most_common(MAX_ROWS))


def _named(catalog: CatalogService | None, ids: list[str]) -> list[dict[str, str]]:
    found = [(i, catalog.find(i) if catalog else None) for i in ids]
    return [{"id": i, "name": p.name.en} if p else {"id": i} for i, p in found]


def _state(ctx: ToolContext) -> dict[str, Any]:
    page, recent = ctx.session.page, ctx.session.recommendation
    state: dict[str, Any] = {}
    if page is not None:
        shown = {
            "view": page.view,
            "category": page.category,
            "query": page.query,
            "matching": page.total,
            "product": page.product.id if page.product else None,
            "open_preview": page.quick_view.model_dump(exclude_none=True)
            if page.quick_view
            else None,
            "open_comparison": page.comparison.model_dump(mode="json", exclude_none=True)
            if page.comparison
            else None,
            "cart_count": page.cart_count,
        }
        state["screen"] = {k: v for k, v in shown.items() if v is not None}
    if recent is not None:
        # In the agent's own order: what "the second one" means.
        state["last_recommended"] = _named(ctx.catalog, list(recent.product_ids))
    offers = [p.line for p in ctx.session.proposals if not p.confirmed_with][-3:]
    if offers:
        state["offered_not_added"] = [{"id": o.product_id, "quantity": o.quantity} for o in offers]
    return state


def _capabilities(ctx: ToolContext) -> dict[str, Any]:
    can = {
        "search, explain and compare products": ctx.has("catalog"),
        "answer from the shop's policies": ctx.has("policies"),
        "offer a product and add it after a clear yes": ctx.has("cart"),
        "change or remove cart lines, try a discount code": ctx.has("shop"),
        "review the order and place it after an explicit confirmation": ctx.has("shop")
        and ctx.has("orders"),
        "read the status of an order the visitor can prove is theirs": ctx.has("shop"),
        "prepare a return for them to confirm": ctx.has("returns"),
    }
    return {
        "can": [what for what, yes in can.items() if yes],
        "cannot": [
            *(what for what, yes in can.items() if not yes),
            "take card details, give discounts, or cancel or refund an order",
        ],
    }


def _skill(ctx: ToolContext, key: str | None) -> ContextResult:
    if key is None:
        index = {s.skill_id: s.summary for s in ctx.skills.values()}
        return ContextResult(kind="skill", total=len(index), data={"skills": index})
    skill = ctx.skills.get(key)
    if skill is None:
        raise CatalogError("unknown_section", f"no such skill; one of: {', '.join(ctx.skills)}")
    return ContextResult(
        kind="skill",
        version=skill.version,
        data={"skill": skill.skill_id, "guidance": skill.text[:MAX_SKILL_CHARS]},
        note="Guidance on how to answer, not facts: products, prices and policies come from "
        "their tools.",
    )


async def get_context(args: GetContextArgs, ctx: ToolContext) -> ToolOutput:
    if args.kind == "skill":
        return ToolOutput(_skill(ctx, args.key))
    if args.kind == "current_state":
        note = "The cart's lines and prices: get_cart."
        return ToolOutput(ContextResult(kind=args.kind, data=_state(ctx), note=note))
    if args.kind == "capabilities":
        return ToolOutput(ContextResult(kind=args.kind, data=_capabilities(ctx)))
    assert ctx.catalog is not None  # the runner checks `requires`
    if args.kind == "category_index":
        total, data = _categories(ctx.catalog, args.key)
    else:
        slug, products = _section(ctx.catalog, args.key)
        total, brands = _brand_rows(ctx.catalog, products)
        data = {"section": slug, "brands": brands} if slug else {"brands": brands}
    return ToolOutput(ContextResult(kind=args.kind, total=total, data=data))


CONTEXT_TOOLS = ToolRegistry(
    (
        ToolSpec(
            name="get_context",
            description="The shop's sections and brands, the current state, or a skill.",
            args=GetContextArgs,
            authority="read",
            group="catalog",
            handler=get_context,
            requires=frozenset({"catalog"}),
        ),
    )
)
