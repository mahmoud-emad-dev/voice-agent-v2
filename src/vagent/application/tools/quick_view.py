"""Semantic quick-view requests. The browser verifies the actual native surface and outcome."""

from pydantic import BaseModel

from vagent.application.services.catalog import CatalogError
from vagent.application.tools.spec import ToolContext, ToolOutput, ToolRegistry, ToolSpec
from vagent.domain.events import QuickViewRequested
from vagent.domain.ui_commands import (
    ImageTarget,
    QuickViewTarget,
    SpecTarget,
    TabTarget,
    VariantTarget,
)


class QuickViewResult(BaseModel):
    requested: str
    product_id: str
    variants: dict[str, dict[str, str]] | None = None
    specs: list[str] | None = None
    note: str = "Requested only; the shop verifies what appears. Nothing was added."


_INSIDE_PREVIEW = frozenset({"focus_spec", "show_image", "select_variant", "switch_tab"})


def _preview_open(product_id: str, ctx: ToolContext) -> bool:
    page = ctx.session.page
    shown = page.quick_view.product_id if page and page.quick_view else None
    return product_id in (shown, *ctx.opened_previews)


def _tool(action: str, args: type[QuickViewTarget], description: str) -> ToolSpec:
    async def request(target: QuickViewTarget, ctx: ToolContext) -> ToolOutput:
        assert ctx.catalog is not None  # checked by ToolRunner
        product = ctx.catalog.get(target.product_id)
        if isinstance(target, VariantTarget) and not any(
            v.sku == target.variant_id for v in product.variants
        ):
            raise CatalogError("choose_option", "use a variant SKU returned for this product")
        # Image, spec, tab and variant act inside an open preview. On a product page without
        # one, show_image failed in the browser while the voice said the photos were on screen.
        if action in _INSIDE_PREVIEW and not _preview_open(product.id, ctx):
            raise CatalogError(
                "preview_not_open",
                f"No preview of {product.id} is open: call open_quick_view for it first, then "
                f"{action}; until then do not say it is shown.",
            )
        if action == "open_quick_view":
            ctx.opened_previews.add(product.id)
        # The catalog verifies identity, but the live store alone decides availability.
        event = QuickViewRequested.model_validate(
            {"action": action, **target.model_dump(), "product_id": product.id}
        )
        inspect = action == "open_quick_view"
        return ToolOutput(
            QuickViewResult(
                requested=action,
                product_id=product.id,
                variants={v.sku: v.options for v in product.variants[:40]} if inspect else None,
                specs=list(product.specs)[:12] if inspect else None,
            ),
            (event,),
        )

    return ToolSpec(action, description, args, "ui", "navigation", request, frozenset({"catalog"}))


QUICK_VIEW_TOOLS = ToolRegistry(
    (
        _tool(
            "open_quick_view",
            QuickViewTarget,
            "Inspect a product without leaving the listing. Returns variant SKUs and spec labels. "
            "Use it for one product's details, specs, colours or pictures, also when they say "
            "open ('open the details of the Sony', 'افتح تفاصيل الأولى'); its own page only "
            "when they ask for the page.",
        ),
        _tool(
            "close_quick_view",
            QuickViewTarget,
            "Close this product's preview only when the visitor asks.",
        ),
        _tool(
            "focus_spec",
            SpecTarget,
            "Highlight a named spec in this open preview. Say its label as you explain it.",
        ),
        _tool(
            "show_image",
            ImageTarget,
            "Show a numbered image in this open preview. Mention the image in the reply.",
        ),
        _tool(
            "select_variant",
            VariantTarget,
            "Select a variant SKU in this preview. Check availability with get_product first. "
            "Does not add to the bag.",
        ),
        _tool("switch_tab", TabTarget, "Show the short overview or specs of this open preview."),
        _tool(
            "open_product_page",
            QuickViewTarget,
            "Open the full product page, preserving the option selected in its preview.",
        ),
    )
)
