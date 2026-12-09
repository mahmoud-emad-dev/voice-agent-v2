"""Compact page context: the visitor's screen as a few lines of model-readable text.

The browser sends a PageState (ids, positions, filters, a short trail of recent actions).
The renderer turns it into text the model can resolve "the second one", "the green one" or
"the cheaper one" from, at a measured token cost:

- visible products are enriched from the catalog (name, price, colours, stock), so the
  browser's own names and prices never reach the model as facts; an id the catalog does
  not know keeps its shown name, marked as unverified;
- at most `max_items` visible products are listed (screen order);
- nothing else from the page is sent: no DOM, HTML, descriptions or full product data.
  Full facts come from `get_product`.

Formats (`page.format`), measured in P3 (docs/EVALUATION.md):
- lines_v1: one line per visible product with id, short name, price, colours, stock.
- lines_min: positions, ids and names only.
- json_v1: the PageState as JSON, unenriched (the naive baseline).
"""

from dataclasses import dataclass
from typing import Literal

from vagent.application.context import estimate_tokens
from vagent.application.services.catalog import CatalogService
from vagent.domain.page import PageState, VisibleItem, WidgetMode

# A recommendation stays what an unqualified "the second one" means for this many turns.
SALIENT_TURNS = 3

# One line per widget mode: what the visitor can see inside the widget itself.
_NO_PRODUCTS = "the widget shows no products; refer to what is on the website or act on it"
WIDGET_LINES: dict[WidgetMode, str] = {
    "closed": _NO_PRODUCTS,
    "ambient": _NO_PRODUCTS,
    "compact": _NO_PRODUCTS,
    "standard": "the widget shows 2-3 small product cards under your reply",
    "expanded": (
        "the workspace covers the website; products, quick view, comparison, cart and "
        "checkout show inside the chat"
    ),
}

PageFormat = Literal["lines_v1", "lines_min", "json_v1"]
NAME_CHARS = 40


@dataclass(frozen=True)
class PagePolicy:
    format: PageFormat
    max_items: int


DEFAULT_PAGE_POLICY = PagePolicy(format="lines_v1", max_items=8)


@dataclass(frozen=True)
class RecentSet:
    """The agent's latest recommendation set, in its order, and how many turns ago."""

    product_ids: tuple[str, ...]
    turns_ago: int


@dataclass(frozen=True)
class RenderedPage:
    text: str
    format: PageFormat
    tokens: int
    visible_ids: list[str]  # the ids listed, in screen order
    bytes: int


def render_page(
    page: PageState,
    catalog: CatalogService | None,
    fmt: PageFormat,
    max_items: int,
    *,
    prices: bool = True,
    recommended: RecentSet | None = None,
) -> RenderedPage:
    """`prices=False` (a commerce site, whose catalog is a synchronized copy): visible items
    are listed without price or stock, which only the shop's live terms may state."""
    # On a product page the cards around it (related, recently viewed) are not "the list"
    # that "the second one" points into: only the open product is.
    shown = [] if page.view == "product" else page.visible
    visible = sorted(shown, key=lambda item: item.position)[:max_items]
    if fmt == "json_v1":
        text = page.model_copy(update={"visible": visible}).model_dump_json(exclude_defaults=True)
    else:
        lines = _lines(page, visible, catalog, rich=fmt == "lines_v1", prices=prices)
        text = "\n".join(lines + recommended_lines(recommended, catalog))
    return RenderedPage(
        text=text,
        format=fmt,
        tokens=estimate_tokens(text),
        visible_ids=[item.id for item in visible],
        bytes=len(text.encode()),
    )


def _lines(
    page: PageState,
    visible: list[VisibleItem],
    catalog: CatalogService | None,
    *,
    rich: bool,
    prices: bool,
) -> list[str]:
    lines = [f"view: {page.view} {page.route}"]
    listing = []
    if page.category:
        listing.append(f"category {page.category}")
    if page.query:
        listing.append(f'search "{page.query}"')
    filters = _filters(page)
    if filters:
        listing.append("filters " + ", ".join(filters))
    if page.sort:
        listing.append(f"sort {page.sort}")
    if page.total is not None:
        listing.append(f"{page.total} results")
    if listing:
        lines.append(" · ".join(listing))
    if visible:
        more = len(page.visible) - len(visible)
        suffix = f" (+{more} more below)" if more > 0 else ""
        # Expanded: the listing is behind the workspace; its order still resolves "the
        # second one on the page", but the visitor does not see it now.
        hidden = page.surface == "workspace"
        where = "on the page behind the workspace (not seen now)" if hidden else "visible"
        lines.append(f"{where} products, screen order{suffix}:")
        lines += [_item_line(item, catalog, rich, prices) for item in visible]
        in_view = [str(item.position) for item in visible if item.in_view]
        if in_view and len(in_view) < len(visible) and not hidden:
            lines.append("on screen now: " + ", ".join(in_view))
        if rich and not prices:
            lines.append("prices and stock: not shown here; ask get_product or search_products")
    if page.product:
        lines.append("product page open: " + _product_line(page, catalog))
    if page.capabilities and page.capabilities.quick_view:
        lines.append("The shop supports quick view.")
    if (qv := page.quick_view) is not None:
        variant = f", selected variant {qv.variant_id}" if qv.variant_id else ""
        image = f", image {qv.image}" if qv.image else ""
        lines.append(f"Quick view open: {qv.product_id}, {qv.tab}{variant}{image}.")
    if (comparison := page.comparison) is not None:
        lines.append(
            f"Comparison open: {comparison.comparison_id} ({comparison.presentation}); "
            f"products {', '.join(comparison.product_ids)}; "
            f"criteria {', '.join(comparison.criteria)}."
        )
    if page.highlighted:
        lines.append("highlighted: " + ", ".join(page.highlighted))
    if page.cart_count is not None:
        lines.append(f"cart: {page.cart_count} items")
    if page.recent:
        lines.append("recent: " + " → ".join(page.recent))
    if page.surface == "workspace":
        cards = ", ".join(page.workspace_cards) or "none"
        lines.append(f"Cards the visitor sees in the workspace now, in order: {cards}.")
    if mode := page.presentation_mode or page.widget:
        lines.append(f"Widget mode: {mode} — {WIDGET_LINES[mode]}.")
    return lines


def recommended_lines(recent: RecentSet | None, catalog: CatalogService | None) -> list[str]:
    """The agent's own order, apart from the page's: an unqualified ordinal points here."""
    if recent is None:
        return []
    when = "your last reply" if recent.turns_ago == 0 else f"{recent.turns_ago} turns ago"
    lines = [
        f'your recommendation ({when}), in your order; an ordinal like "the second one" '
        "means this order unless the visitor points at the page or screen, or goes back to "
        "what you recommended earlier or first; one beyond these "
        f"{len(recent.product_ids)} is unclear: ask, never take it from the page or search cards:"
    ]
    for n, pid in enumerate(recent.product_ids, 1):
        product = catalog.find(pid) if catalog else None
        lines.append(f"{n}. {pid} {product.name.en[:NAME_CHARS]}" if product else f"{n}. {pid}")
    return lines


def _filters(page: PageState) -> list[str]:
    f = page.filters
    out = [f"brand={'|'.join(f.brand)}"] if f.brand else []
    if f.color:
        out.append(f"color={'|'.join(f.color)}")
    if f.min_price is not None:
        out.append(f"min_price={f.min_price:g}")
    if f.max_price is not None:
        out.append(f"max_price={f.max_price:g}")
    if f.in_stock:
        out.append("in_stock")
    if f.on_sale:
        out.append("on_sale")
    return out


def _item_line(item: VisibleItem, catalog: CatalogService | None, rich: bool, prices: bool) -> str:
    product = catalog.find(item.id) if catalog else None
    if product is None or catalog is None:
        shown = (item.name or "?")[:NAME_CHARS]
        return f"{item.position}. {item.id} {shown} (not in catalog)"
    name = product.name.en[:NAME_CHARS]
    # The brand too when the name lacks it ("WH-1000XM6" is a Sony): the agent then knows
    # which brands the page shows, not only model names.
    brand = catalog.brand_name(product.brand)
    if brand.casefold() not in name.casefold():
        name = f"{brand} {name}"
    line = f"{item.position}. {item.id} {name}"
    if not rich:
        return line
    parts = []
    if prices:
        parts.append(f"{product.price:g} {catalog.catalog.currency}")
        if product.on_sale:
            parts[0] += f" (was {product.regular_price:g})"
    if product.colors:
        parts.append("/".join(catalog.color_name(c) for c in product.colors[:4]))
    if prices and not product.in_stock:
        parts.append("out of stock")
    if not parts:
        return line
    return line + " | " + " | ".join(parts)


def _product_line(page: PageState, catalog: CatalogService | None) -> str:
    assert page.product is not None
    product = catalog.find(page.product.id) if catalog else None
    name = product.name.en[:NAME_CHARS] if product else "(not in catalog)"
    line = f"{page.product.id} {name}"
    if page.product.selected:
        line += " | selected " + ", ".join(f"{k}={v}" for k, v in page.product.selected.items())
    return line
