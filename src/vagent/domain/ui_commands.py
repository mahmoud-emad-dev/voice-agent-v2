"""UICommands: the allow-listed, semantic things the widget may do on the host page.

They say what to show, never how: no selectors, CSS, scroll positions or timings. The
widget and the host page decide presentation, and the widget rejects any type it does not
know. Commands come only from the InteractionDispatcher, which derives them from verified
DomainEvents, so the same event gives the same commands whichever model was asked.
"""

from typing import Annotated, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from vagent.domain.comparison import (
    Comparison,
    ComparisonFilter,
    ComparisonFocus,
    ComparisonTarget,
)
from vagent.domain.events import MAX_CUE_PRODUCTS, PageKind, ProductCue, SearchFilters
from vagent.domain.page import CheckoutStep, ProductId, Surface


class _Command(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _OnSurface(_Command):
    """A command presented on one surface. host: the website (its listing, quick view,
    comparison, cart, checkout); workspace: the expanded Agentic Workspace, which covers the
    website, so a workspace command must never frame or move anything on the host page."""

    surface: Surface = "host"


MAX_CARDS = 3  # chat cards under a reply in standard mode
MAX_WORKSPACE_CARDS = 6  # cards in the expanded workspace
MAX_HIGHLIGHT = 10  # a sequence the widget lights one at a time (docs/HOST-CONTRACT.md)


class ProductCard(_Command):
    """A product's facts for a card in the chat, from the catalog (no second lookup)."""

    product_id: str
    name: str  # in the visitor's language
    price: float
    regular_price: float | None = None  # only when the product is really on sale
    currency: str
    image: str | None  # relative to the storefront's base URL
    key: str | None
    in_stock: bool


class ShowProducts(_OnSurface):
    """Show this search on the listing: filters, order and the products found.

    One command rather than separate filter/sort/show steps, so the page never sits in a
    half-applied state between them. `cards`: the first products found, for the widget's
    chat; the host page ignores them.
    """

    type: Literal["show_products"] = "show_products"
    search: SearchFilters
    product_ids: list[str]
    total: int
    # The shop's own name for `search.category` (whose value is the slug): a host that keys
    # its categories by name rather than slug is given this one instead.
    category_name: str | None = None
    # The same for `search.brand` (a slug, "sony"): a host whose brand filter matches the
    # shop's display name ("Sony") would otherwise list nothing.
    brand_name: str | None = None
    cards: list[ProductCard] = Field(default_factory=list, max_length=MAX_WORKSPACE_CARDS)
    browse: bool = False
    # filter: the site's listing with these filters and its own order; it may list more
    # products than these, and must list these. exact_ids: exactly these products, in this
    # order (a search by words, or a filter or order the site's listing does not have).
    match_policy: Literal["filter", "exact_ids"] = "filter"
    products: list[ProductCue] = Field(default_factory=list, max_length=MAX_CUE_PRODUCTS)

    @model_validator(mode="after")
    def matching_cues(self) -> Self:
        expected = [] if self.browse else self.product_ids[:MAX_CUE_PRODUCTS]
        if [p.product_id for p in self.products] != expected:
            raise ValueError("cue facts must match the listing ids in order (none for browse)")
        return self


class HighlightProducts(_OnSurface):
    """Draw attention to these products (reveal them first if they are off screen). On the
    workspace: its cards, in this order; never the host page behind it."""

    type: Literal["highlight_products"] = "highlight_products"
    product_ids: list[str] = Field(min_length=1, max_length=MAX_HIGHLIGHT)
    reason: Literal["recommended", "referenced"]
    products: list[ProductCue] = Field(min_length=1, max_length=MAX_HIGHLIGHT)
    # The chat cards for a recommendation that names products the last listing's cards do
    # not show (they hold only its first few): the widget shows these instead, so the
    # cards are the products the reply names.
    cards: list[ProductCard] | None = Field(default=None, max_length=MAX_HIGHLIGHT)
    # Voice: when the reply names none of these, light them anyway, one at a time (the
    # widget's paced fallback). False for a category browse's products: only those the
    # voice actually names light, so a bare browse never lights the listing's first products.
    paced: bool = True

    @model_validator(mode="after")
    def matching_cues(self) -> Self:
        if (
            len(set(self.product_ids)) != len(self.product_ids)
            or [p.product_id for p in self.products] != self.product_ids
        ):
            raise ValueError("cue facts must match unique highlight ids in order")
        if self.cards is not None and [c.product_id for c in self.cards] != self.product_ids:
            raise ValueError("highlight cards must match its ids in order")
        return self


class ShowProductPreview(ProductCard, _OnSurface):
    """A small card for a product that is not on screen, without leaving the page."""

    type: Literal["show_product_preview"] = "show_product_preview"


class OpenCart(_OnSurface):
    type: Literal["open_cart"] = "open_cart"


class CheckoutUpdated(_Command):
    """The agent changed the order while the guided checkout is open (a cart line, a code, a
    new read-out, details it filled). The widget re-reads the checkout from the shop
    (never this command's payload), tints `changed` and moves to `step` when given; it opens
    nothing. Opening stays `navigate` to guided_checkout, on the visitor's ask."""

    type: Literal["checkout_updated"] = "checkout_updated"
    changed: list[
        Annotated[
            str,
            StringConstraints(
                pattern=r"^(line:[\w.-]{1,64}|coupon|field:[a-z_0-9]{1,20}|rate|payment)$"
            ),
        ]
    ] = Field(default=[], max_length=20)
    step: CheckoutStep | None = None
    # The online choice the visitor named ("mada"), with "payment" in `changed`: words only,
    # the shop's method is the one the backend noted.
    pay_as: str | None = Field(default=None, max_length=20)


class CartUpdated(_Command):
    """The agent changed the shop's cart (an accepted offer, a quantity, a removal, a code).
    The widget shows a short notice and refreshes the store's own cart view, as after the
    card's Add button. It opens no checkout and changes no widget mode:
    only the visitor asking opens the cart or the checkout."""

    type: Literal["cart_updated"] = "cart_updated"
    action: Literal["set_quantity", "remove", "swap_variant", "apply_coupon", "add"]
    name: str
    quantity: int
    product_id: ProductId | None = None


class ShowCartProposal(_Command):
    """A confirm card for an exact cart line. Only the visitor's click on it adds the line
    (POST .../cart/proposals/{proposal_id}/confirm); the command itself changes nothing."""

    type: Literal["show_cart_proposal"] = "show_cart_proposal"
    proposal_id: str
    product_id: str
    name: str
    options: dict[str, str]
    quantity: int
    unit_price: float
    currency: str
    image: str | None


class ShowReturnProposal(_Command):
    """A confirm card for a return request. Only the visitor's click on it sends the return
    (POST .../returns/{workflow_id}); the command itself changes nothing."""

    type: Literal["show_return_proposal"] = "show_return_proposal"
    workflow_id: str
    order_id: int
    item: str
    quantity: int
    reason: str


class GoToPage(_Command):
    """Open another page of this website, then frame `section` on it if given. The path is
    one the site serves (checked against its pages), never a URL to another site."""

    type: Literal["go_to_page"] = "go_to_page"
    path: str = Field(pattern=r"^/[A-Za-z0-9/._-]*$", max_length=200)
    section: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,80}$")


class HighlightSection(_Command):
    """Frame this section of the page the visitor is on (scroll to it if needed)."""

    type: Literal["highlight_section"] = "highlight_section"
    section: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")


class Navigate(_OnSurface):
    """Show a page of the shop in the visitor's tab: a product's page (with these options
    selected), a quick view of a product over the current page, a category, the cart, the
    checkout, the home page, or the shop's page for a policy the agent answered from (topic:
    the policy id; the host shows it only if it declares a page for it). The widget maps it to
    the site's own address for it; a voice conversation continues across it."""

    type: Literal["navigate"] = "navigate"
    page: PageKind
    product_id: str | None = None
    options: dict[str, str] = Field(default_factory=dict)
    category: str | None = None
    topic: str | None = None
    # guided_checkout only: open at this step (never past one that is incomplete). At the review
    # the Place order button is focused (the visitor still presses it).
    step: CheckoutStep | None = None
    order_id: str | None = None  # step "placed": the shop's order number, once it confirmed


class QuickViewTarget(_Command):
    product_id: ProductId


class SpecTarget(QuickViewTarget):
    spec: str = Field(min_length=1, max_length=80, description="Exact catalog spec label.")


class ImageTarget(QuickViewTarget):
    image: int = Field(strict=True, ge=1, le=100, description="Image number, starting at 1.")


class VariantTarget(QuickViewTarget):
    variant_id: ProductId


class TabTarget(QuickViewTarget):
    tab: Literal["overview", "specs"]


class OpenQuickView(QuickViewTarget, _OnSurface):
    type: Literal["open_quick_view"] = "open_quick_view"


class CloseQuickView(QuickViewTarget, _OnSurface):
    type: Literal["close_quick_view"] = "close_quick_view"


class FocusSpec(SpecTarget, _OnSurface):
    type: Literal["focus_spec"] = "focus_spec"


class ShowImage(ImageTarget, _OnSurface):
    type: Literal["show_image"] = "show_image"


class SelectVariant(VariantTarget, _OnSurface):
    type: Literal["select_variant"] = "select_variant"


class SwitchTab(TabTarget, _OnSurface):
    type: Literal["switch_tab"] = "switch_tab"


class OpenProductPage(QuickViewTarget, _OnSurface):
    type: Literal["open_product_page"] = "open_product_page"


QuickViewCommand = Annotated[
    OpenQuickView
    | CloseQuickView
    | FocusSpec
    | ShowImage
    | SelectVariant
    | SwitchTab
    | OpenProductPage,
    Field(discriminator="type"),
]
QUICK_VIEW_COMMAND_TYPES = frozenset(
    cls.model_fields["type"].default for cls in get_args(get_args(QuickViewCommand)[0])
)


class ShowComparison(Comparison, _OnSurface):
    type: Literal["show_comparison"] = "show_comparison"


class FocusCriterion(ComparisonFocus, _OnSurface):
    type: Literal["focus_criterion"] = "focus_criterion"


class NextComparisonCriterion(ComparisonTarget, _OnSurface):
    type: Literal["next_comparison_criterion"] = "next_comparison_criterion"


class PreviousComparisonCriterion(ComparisonTarget, _OnSurface):
    type: Literal["previous_comparison_criterion"] = "previous_comparison_criterion"


class FilterComparison(ComparisonFilter, _OnSurface):
    type: Literal["filter_comparison"] = "filter_comparison"


class CloseComparison(ComparisonTarget, _OnSurface):
    type: Literal["close_comparison"] = "close_comparison"


ComparisonCommand = Annotated[
    ShowComparison
    | FocusCriterion
    | NextComparisonCriterion
    | PreviousComparisonCriterion
    | FilterComparison
    | CloseComparison,
    Field(discriminator="type"),
]
COMPARISON_COMMAND_TYPES = frozenset(
    cls.model_fields["type"].default for cls in get_args(get_args(ComparisonCommand)[0])
)

UICommand = Annotated[
    ShowProducts
    | HighlightProducts
    | ShowProductPreview
    | OpenCart
    | CartUpdated
    | CheckoutUpdated
    | ShowCartProposal
    | ShowReturnProposal
    | GoToPage
    | HighlightSection
    | Navigate
    | QuickViewCommand
    | ComparisonCommand,
    Field(discriminator="type"),
]
UI_COMMAND_TYPES = frozenset(
    {
        "show_products",
        "highlight_products",
        "show_product_preview",
        "open_cart",
        "cart_updated",
        "checkout_updated",
        "show_return_proposal",
        "show_cart_proposal",
        "go_to_page",
        "highlight_section",
        "navigate",
        *QUICK_VIEW_COMMAND_TYPES,
        *COMPARISON_COMMAND_TYPES,
    }
)
