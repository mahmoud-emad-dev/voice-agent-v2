"""DomainEvents: facts the application verified during a turn.

A tool handler emits them from a service result it trusts (never from model text or the
browser). They are the only input of the InteractionDispatcher, so every UI change the
agent causes traces back to one of these.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from vagent.domain.comparison import Comparison, ComparisonFilter, ComparisonFocus


class _Event(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SearchFilters(BaseModel):
    """A catalog search as the storefront's own filters can show it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str | None = None
    category: str | None = None  # a slug, or several joined by ",": the listing shows any
    brand: str | None = None  # slug
    color: str | None = None
    min_price: float | None = None
    max_price: float | None = None
    storage_gb: int | None = None  # a variant option (the storefront's storage facet)
    in_stock: bool | None = None
    on_sale: bool | None = None  # only products whose price is reduced (deals)
    use: str | None = None  # a fixture tag
    sort: str | None = None


MAX_CUE_PRODUCTS = 10  # search_products limit
MAX_CUE_ALIASES = 8
_CueText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ProductCue(_Event):
    """Names of one verified result, for matching speech, not for rendering cards."""

    product_id: _CueText
    name: _CueText  # English display name, independent of chat language
    brand: _CueText
    model: _CueText
    name_ar: _CueText | None = None
    # Other spellings from the site's vocabulary, so a voice that says "آيفون 18 برو" or
    # "سوني" still matches: the model with its line spelled another way ("ايفون 18 Pro"),
    # those line spellings alone, and the brand's own other spellings.
    aliases: tuple[_CueText, ...] = Field(default=(), max_length=MAX_CUE_ALIASES)
    brand_aliases: tuple[_CueText, ...] = Field(default=(), max_length=MAX_CUE_ALIASES)


SearchPurpose = Literal["inform", "recommend", "show"]


class ProductsFound(_Event):
    kind: Literal["products_found"] = "products_found"
    search: SearchFilters
    product_ids: list[str]  # the returned products, in result order
    total: int
    browse: bool = False
    products: list[ProductCue] = Field(default_factory=list, max_length=MAX_CUE_PRODUCTS)
    # The products were chosen by words (a query, ranked by relevance), not by the filters
    # alone: a storefront's own filters cannot be trusted to list this set.
    by_query: bool = False
    # Why it was searched. "inform": to answer or to ask better, the page never moves for it;
    # "recommend": the page then lists what the reply recommends, not all that was found;
    # "show": the visitor asked to see these.
    purpose: SearchPurpose = "show"


class ProductViewed(_Event):
    kind: Literal["product_viewed"] = "product_viewed"
    product_id: str
    product: ProductCue | None = None


class CartViewed(_Event):
    kind: Literal["cart_viewed"] = "cart_viewed"
    count: int


class CartEdited(_Event):
    """The agent changed a line of the shopper's shop cart (quantity, removal, variant)."""

    kind: Literal["cart_edited"] = "cart_edited"
    # add: an offered line the visitor accepted aloud (confirm_add_to_cart)
    action: Literal["set_quantity", "remove", "swap_variant", "apply_coupon", "add"]
    name: str  # the line's product name; apply_coupon: the code
    quantity: int
    product_id: str | None = None  # the line's product (none for a coupon)


class OrderReviewRequested(_Event):
    """The agent asked the visitor to review and place the order; nothing is placed."""

    kind: Literal["order_review_requested"] = "order_review_requested"


class CheckoutStepShown(_Event):
    """The agent takes the visitor through the guided checkout one step at a time: the products,
    their details, the payment. The last step, the order's review, is OrderReviewRequested."""

    kind: Literal["checkout_step_shown"] = "checkout_step_shown"
    step: Literal["cart", "shipping", "payment"]


class CheckoutFilled(_Event):
    """The agent entered details the visitor gave, or the payment they named: the names of what
    changed, never the values."""

    kind: Literal["checkout_filled"] = "checkout_filled"
    fields: tuple[str, ...] = ()
    payment: bool = False
    pay_as: str | None = None  # the online choice they named ("mada")


class OrderPlaced(_Event):
    """The shop confirmed an order the visitor confirmed out loud (WooCommerce's id)."""

    kind: Literal["order_placed"] = "order_placed"
    order_id: str


class PolicyViewed(_Event):
    kind: Literal["policy_viewed"] = "policy_viewed"
    topic: str
    # The visitor asked to see the policy page itself ("show me the policy"); a question is
    # answered in the reply and leaves the page they are on.
    show_page: bool = False


class CartLineProposed(_Event):
    """The shop resolved an exact line the visitor may add; nothing is added yet."""

    kind: Literal["cart_line_proposed"] = "cart_line_proposed"
    proposal_id: str
    product_id: str
    sku: str
    options: dict[str, str]
    quantity: int
    unit_price: float


class ReturnProposed(_Event):
    """The shop's facts allow this return; it waits for the visitor's click (a workflow)."""

    kind: Literal["return_proposed"] = "return_proposed"
    workflow_id: str
    order_id: int
    item: str
    quantity: int
    reason: str


class DocsSectionShown(_Event):
    """A section of the site's own help pages answers the visitor: this page, this
    section, both checked against the imported pages."""

    kind: Literal["docs_section_shown"] = "docs_section_shown"
    path: str
    section: str | None  # the section's anchor; None: the page as a whole


# The pages a visitor may ask for (open_page); the agent also shows a policy's page itself.
ShopPage = Literal[
    "product", "quick_view", "category", "cart", "checkout", "guided_checkout", "home"
]
PageKind = Literal[ShopPage, "policy"]


class PageRequested(_Event):
    """The visitor asked to see one of the shop's pages; its product, options and category
    were checked against the catalog. Showing a page changes nothing in the shop."""

    kind: Literal["page_requested"] = "page_requested"
    page: ShopPage
    product_id: str | None = None
    options: dict[str, str] = Field(default_factory=dict)
    category: str | None = None


class QuickViewRequested(_Event):
    """Verified product and semantic presentation request, not a browser outcome."""

    kind: Literal["quick_view_requested"] = "quick_view_requested"
    action: Literal[
        "open_quick_view",
        "close_quick_view",
        "focus_spec",
        "show_image",
        "select_variant",
        "switch_tab",
        "open_product_page",
    ]
    product_id: str
    spec: str | None = None
    image: int | None = None
    variant_id: str | None = None
    tab: Literal["overview", "specs"] | None = None


class ComparisonShown(_Event):
    kind: Literal["comparison_shown"] = "comparison_shown"
    comparison: Comparison


class ComparisonMoved(_Event):
    kind: Literal["comparison_moved"] = "comparison_moved"
    action: Literal[
        "next_comparison_criterion", "previous_comparison_criterion", "close_comparison"
    ]
    comparison_id: str


class ComparisonFiltered(_Event):
    kind: Literal["comparison_filtered"] = "comparison_filtered"
    target: ComparisonFilter


class ComparisonFocused(_Event):
    kind: Literal["comparison_focused"] = "comparison_focused"
    target: ComparisonFocus


DomainEvent = Annotated[
    ProductsFound
    | ProductViewed
    | CartViewed
    | CartEdited
    | OrderReviewRequested
    | CheckoutStepShown
    | CheckoutFilled
    | OrderPlaced
    | PolicyViewed
    | CartLineProposed
    | ReturnProposed
    | DocsSectionShown
    | PageRequested
    | QuickViewRequested
    | ComparisonShown
    | ComparisonMoved
    | ComparisonFocused
    | ComparisonFiltered,
    Field(discriminator="kind"),
]
