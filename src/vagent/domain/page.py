"""PageState: what the visitor is meaningfully seeing on the site, as the widget reports it.

The widget builds it from the host page's bridge and sends it with a turn when it changed.
It comes from the browser, so it is untrusted description: ids and positions say what is on
screen, but names, prices and stock in it are never facts the agent may rely on (the
catalog is). Every field is bounded so a hostile page cannot grow the context.

Product ids are the store's SKUs, the same in the browser, the catalog and the tools.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from vagent.domain.comparison import ComparisonState

PageView = Literal[
    "home", "listing", "search", "product", "compare", "cart", "policy", "faq", "other"
]
# How the widget is shown (its data-view): closed, ambient and compact show no products in
# the widget, standard shows two or three small cards under a reply, expanded is the full
# agent space. The agent must not point the visitor at products the widget does not show.
WidgetMode = Literal["closed", "ambient", "compact", "standard", "expanded"]
# Where a page command is presented: the host page (its listing, quick view, comparison,
# cart) or the expanded Agentic Workspace, which covers the host page.
Surface = Literal["host", "workspace"]
# A SKU, e.g. "NB-PH-001".
ProductId = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")]
ShortText = Annotated[str, Field(max_length=80)]


class VisibleItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    position: int = Field(ge=1, le=200)  # screen order: "the second one" is position 2
    id: ProductId
    name: str | None = Field(default=None, max_length=120)  # as shown; used only for unknown ids
    in_view: bool = False  # in the visitor's viewport when the page was read (not just listed)


class PageFilters(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    brand: list[ShortText] = Field(default=[], max_length=10)
    color: list[ShortText] = Field(default=[], max_length=10)
    min_price: float | None = Field(default=None, ge=0)
    max_price: float | None = Field(default=None, ge=0)
    in_stock: bool = False
    on_sale: bool = False


class OpenProduct(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: ProductId
    # Chosen options, e.g. {"storage": "256"}.
    selected: dict[ShortText, ShortText] = Field(default={}, max_length=4)


class HostCapabilities(BaseModel):
    """What the site's own listing can do, as its host adapter declares it: the search
    fields its filters apply (SearchFilters names), the orders it sorts by (search_products
    names), and whether it can list exactly the given products in the given order. The agent
    plans a listing only with these; anything else is shown as an exact set."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    filters: list[ShortText] = Field(default=[], max_length=12)
    sorts: list[ShortText] = Field(default=[], max_length=10)
    exact_ids: bool = False
    page_size: int | None = Field(default=None, ge=1, le=200)
    quick_view: bool = False


class QuickViewState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    product_id: ProductId
    variant_id: ProductId | None = None
    tab: Literal["overview", "specs"] = "overview"
    image: int | None = Field(default=None, ge=1, le=100)


CheckoutStep = Literal["cart", "shipping", "payment", "review", "placed"]
# What the guided checkout still needs before the order can be placed: field names only,
# never what the visitor typed.
CheckoutField = Literal[
    "first_name", "last_name", "phone", "email", "city", "address_1", "postcode", "rate", "payment"
]


class CheckoutState(BaseModel):
    """The guided checkout as the visitor sees it: open or not, its step, what is missing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    open: bool = False
    step: CheckoutStep | None = None
    missing: list[CheckoutField] = Field(default=[], max_length=9)


class PageState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    v: Literal[1] = 1
    view: PageView
    route: str = Field(max_length=200)
    lang: Literal["ar", "en"] = "ar"
    category: str | None = Field(default=None, max_length=60)
    query: str | None = Field(default=None, max_length=120)
    filters: PageFilters = PageFilters()
    sort: str | None = Field(default=None, max_length=30)
    total: int | None = Field(default=None, ge=0)  # products matching the listing
    visible: list[VisibleItem] = Field(default=[], max_length=60)
    product: OpenProduct | None = None
    quick_view: QuickViewState | None = None
    comparison: ComparisonState | None = None
    highlighted: list[ProductId] = Field(default=[], max_length=8)
    cart_count: int | None = Field(default=None, ge=0)
    # The last few things the visitor did on the page, already compressed by the widget
    # ("category smartphones", "sort price_asc", "opened NB-PH-001").
    recent: list[ShortText] = Field(default=[], max_length=6)
    widget: WidgetMode | None = None
    # The same mode under its newer name; when both are sent this one wins.
    presentation_mode: WidgetMode | None = None
    # Expanded: the product cards the workspace has actually rendered and the visitor can
    # see now, in their order. The agent may say a product is shown only when it is here.
    workspace_cards: list[ProductId] = Field(default=[], max_length=12)
    capabilities: HostCapabilities | None = None
    checkout: CheckoutState | None = None  # the guided checkout, when the widget has one
    # When the widget read the page (its clock, ms). Only orders this browser's own snapshots:
    # a late or replayed one (a voice reconnect resending the page it started on) is stale.
    rev: int | None = Field(default=None, ge=0)

    @property
    def mode(self) -> WidgetMode:
        """The widget's presentation mode; standard when the widget did not say."""
        return self.presentation_mode or self.widget or "standard"

    @property
    def surface(self) -> Surface:
        """Where this mode presents products: the workspace covers the host page."""
        return "workspace" if self.mode == "expanded" else "host"


def is_stale(page: PageState, stored: PageState | None) -> bool:
    """Whether `page` was read before the page the session already holds."""
    return (
        stored is not None
        and page.rev is not None
        and stored.rev is not None
        and page.rev < stored.rev
    )
