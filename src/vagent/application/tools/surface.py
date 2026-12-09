"""The compact tool surface: a dozen model-facing tools over the shop's own tool specs.

A facade holds no business logic. It names a capability for the model, checks which arguments
go together, and resolves one call to one internal ToolSpec, which then runs as always: its own
validation, site-data check, authority class, timeout and handler, recorded under its own name.
So the page events, the voice policy and the evaluations read the same names on both surfaces.

A tool no facade reaches is offered as it is (a documentation site's search), and an action
whose tool the site cannot serve is left out of the enum. Settings: `tools.surface`.
"""

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from vagent.application.ports import ToolDeclaration
from vagent.application.tools.comparison import CompareProductsArgs
from vagent.application.tools.context import GetContextArgs
from vagent.application.tools.memory import RememberPreferenceArgs
from vagent.application.tools.shop import (
    CheckReturnArgs,
    ConfirmOrderArgs,
    FillCheckoutArgs,
    GetCartArgs,
    GetPolicyArgs,
    GetProductArgs,
    OpenPageArgs,
    ReviewOrderArgs,
    SearchProductsArgs,
)
from vagent.application.tools.spec import ToolContext, flat_schema
from vagent.domain.memory import PreferenceKey

Target = tuple[str, dict[str, Any]]  # the internal tool and its arguments


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True)
class Facade:
    """`actions`: each value of the model's `action` argument and the internal tools it can
    reach (key "": a tool without actions). `resolve` gives the call's one internal target."""

    name: str
    description: str
    args: type[BaseModel]
    actions: Mapping[str, frozenset[str]]
    resolve: Callable[[Any, ToolContext], Target]
    action_field: str = "action"
    # Fields whose list of the shop's values stands on another field of the same tool: said once
    # (53 sections take 1 KB), and the catalog resolves the name.
    unlisted: frozenset[str] = frozenset()

    @property
    def tools(self) -> frozenset[str]:
        return frozenset[str]().union(*self.actions.values())

    def declaration(
        self, served: frozenset[str], vocab: Mapping[str, Sequence[str]]
    ) -> ToolDeclaration | None:
        """What this site's model sees; None when the site serves none of it."""
        offered = [action for action, tools in self.actions.items() if tools & served]
        if not offered:
            return None
        schema = flat_schema(self.args, vocab)
        for name in self.unlisted:
            schema["properties"][name].pop("enum", None)
        if "" not in self.actions:
            schema["properties"][self.action_field]["enum"] = offered
        return ToolDeclaration(self.name, self.description, schema)


def _given(args: BaseModel, *leave_out: str) -> dict[str, Any]:
    return args.model_dump(exclude_none=True, exclude_unset=True, exclude=set(leave_out))


def _same(tool: str) -> tuple[Mapping[str, frozenset[str]], Callable[[Any, ToolContext], Target]]:
    """One internal tool under another name, same arguments."""
    return {"": frozenset({tool})}, lambda args, _ctx: (tool, _given(args))


# ---- update_cart ----------------------------------------------------------------------

_CART_FIELDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {  # action: required, optional
    "add": (frozenset({"product_id"}), frozenset({"variant", "quantity"})),
    "confirm_add": (frozenset(), frozenset({"proposal_id"})),
    "set_quantity": (frozenset({"line", "quantity"}), frozenset()),
    "remove": (frozenset({"line"}), frozenset()),
    "swap_variant": (frozenset({"line", "variant"}), frozenset()),
    "apply_coupon": (frozenset({"code"}), frozenset()),
}


class UpdateCartArgs(_Args):
    action: Literal["add", "confirm_add", "set_quantity", "remove", "swap_variant", "apply_coupon"]
    product_id: str | None = Field(default=None, max_length=40, description="add: the product id.")
    variant: str | None = Field(
        default=None,
        max_length=60,
        description=(
            'add, swap_variant: the option values the visitor chose, e.g. "black 256". For add, '
            "leave out what they have not chosen."
        ),
    )
    quantity: int | None = Field(
        default=None, ge=1, le=99, description="add; set_quantity: the new total for that line."
    )
    line: str | None = Field(
        default=None,
        max_length=80,
        description=(
            "set_quantity, remove, swap_variant: the cart line, by its number in the cart "
            '("1") or words of its product name.'
        ),
    )
    proposal_id: str | None = Field(
        default=None, max_length=40, description="confirm_add: the id the offer gave, if known."
    )
    code: str | None = Field(
        default=None, max_length=40, description="apply_coupon: the code as the visitor gave it."
    )

    @model_validator(mode="after")
    def fields_fit_the_action(self) -> Self:
        """A field the action does not use may hide what was meant ("remove" with quantity 1
        of 3 would remove all three), so it is refused, never dropped."""
        required, optional = _CART_FIELDS[self.action]
        given = set(_given(self, "action"))
        if missing := sorted(required - given):
            raise ValueError(f"{self.action} needs {', '.join(missing)}")
        if extra := sorted(given - required - optional):
            hint = "; to lower a quantity use set_quantity" if self.action == "remove" else ""
            raise ValueError(f"{self.action} does not take {', '.join(extra)}{hint}")
        return self


def _update_cart(args: UpdateCartArgs, _ctx: ToolContext) -> Target:
    if args.action == "add":
        return "propose_add_to_cart", _given(args, "action")
    if args.action == "confirm_add":
        # The handler takes the visitor's newest open offer when the id is not one it gave.
        return "confirm_add_to_cart", {"proposal_id": args.proposal_id or "latest_offer"}
    return "edit_cart", _given(args)


# ---- presentation_action --------------------------------------------------------------

_PREVIEW = {
    "close_preview": "close_quick_view",
    "focus_spec": "focus_spec",
    "show_image": "show_image",
    "select_variant": "select_variant",
    "switch_tab": "switch_tab",
}
_COMPARISON = {
    "next_criterion": "next_comparison_criterion",
    "previous_criterion": "previous_comparison_criterion",
    "focus_criterion": "focus_criterion",
    "filter_comparison": "filter_comparison",
    "close_comparison": "close_comparison",
}


class PresentationActionArgs(_Args):
    action: Literal[
        "close_preview",
        "focus_spec",
        "show_image",
        "select_variant",
        "switch_tab",
        "next_criterion",
        "previous_criterion",
        "focus_criterion",
        "filter_comparison",
        "close_comparison",
    ]
    product_id: str | None = Field(
        default=None,
        max_length=40,
        description=(
            "Preview actions: the product, if not the open one. focus_criterion: a product of "
            "the comparison to point at, instead of a criterion."
        ),
    )
    spec: str | None = Field(default=None, max_length=80, description="focus_spec: its label.")
    image: int | None = Field(default=None, ge=1, le=100, description="show_image: from 1.")
    variant_id: str | None = Field(
        default=None, max_length=40, description="select_variant: a variant SKU of the product."
    )
    tab: Literal["overview", "specs"] | None = Field(default=None, description="switch_tab.")
    criterion: str | None = Field(
        default=None, max_length=80, description="focus_criterion: a key of the open comparison."
    )
    differences_only: bool | None = Field(
        default=None, description="filter_comparison: false shows every row again."
    )


_PREVIEW_FIELD = {
    "focus_spec": "spec", "show_image": "image", "select_variant": "variant_id", "switch_tab": "tab"
}  # fmt: skip


def _presentation(args: PresentationActionArgs, ctx: ToolContext) -> Target:
    page = ctx.session.page
    if tool := _PREVIEW.get(args.action):
        open_now = page.quick_view.product_id if page and page.quick_view else None
        # Opened earlier in this turn: the page state still shows what was open before it.
        product = args.product_id or next(iter(ctx.opened_previews), None) or open_now
        given: dict[str, Any] = {"product_id": product} if product else {}
        name = _PREVIEW_FIELD.get(args.action)
        if name and (value := getattr(args, name)) is not None:
            given[name] = value
        return tool, given
    # The handlers act on the comparison on screen, whatever id is sent, and refuse without one.
    shown = page.comparison.comparison_id if page and page.comparison else "CMP-" + "0" * 32
    given = {"comparison_id": shown}
    if args.action == "focus_criterion":
        given |= {"criterion": args.criterion} if args.criterion else {}
        given |= {"product_id": args.product_id} if args.product_id and not args.criterion else {}
    elif args.action == "filter_comparison" and args.differences_only is not None:
        given["differences_only"] = args.differences_only
    return _COMPARISON[args.action], given


# ---- open_page, order_support, manage_preferences -----------------------------


def _open_page(args: OpenPageArgs, ctx: ToolContext) -> Target:
    if args.page == "quick_view" and args.product_id:
        # The preview's own tool also returns the variant SKUs and spec labels to point at.
        return "open_quick_view", {"product_id": args.product_id}
    page = ctx.session.page
    shown = page.quick_view.product_id if page and page.quick_view else None
    if args.page == "product" and not args.variant and args.product_id and args.product_id == shown:
        return "open_product_page", {"product_id": args.product_id}  # keeps the option selected
    return "open_page", _given(args)


_ORDER_ACTIONS = {
    "lookup": "lookup_order", "check_return": "check_return", "request_return": "request_return"
}  # fmt: skip


class OrderSupportArgs(CheckReturnArgs):
    action: Literal["lookup", "check_return", "request_return"]
    item: str | None = Field(  # type: ignore[assignment]  # required by the returns tools only
        default=None,
        max_length=200,
        description="Returns: the item's name exactly as the order lookup lists it.",
    )


def _order_support(args: OrderSupportArgs, _ctx: ToolContext) -> Target:
    if args.action == "lookup":
        return "lookup_order", _given(args, "action", "item", "quantity", "reason")
    return _ORDER_ACTIONS[args.action], _given(args, "action")


class ManagePreferencesArgs(_Args):
    action: Literal["remember", "forget"]
    key: PreferenceKey = Field(description=RememberPreferenceArgs.model_fields["key"].description)
    value: str | None = Field(
        default=None, max_length=80, description="remember: short, in the visitor's own words."
    )
    quote: str | None = Field(
        default=None,
        max_length=200,
        description="remember: their words in this message that state it, copied exactly.",
    )


def _preferences(args: ManagePreferencesArgs, _ctx: ToolContext) -> Target:
    if args.action == "forget":
        return "forget_preference", {"key": args.key}
    return "remember_preference", _given(args, "action")


FACADES: tuple[Facade, ...] = (
    Facade(
        "discover_products",
        "Find products in this shop: discover, filter or rank them by what the visitor asks for. "
        "Set only the fields they gave. Returns products with ids and prices; the page follows "
        "the search by itself. For a product already identified use get_product.",
        SearchProductsArgs,
        *_same("search_products"),
        unlisted=frozenset({"category_2"}),  # the values of `category`
    ),
    Facade(
        "get_product",
        "Full facts about one identified product: price and stock per variant, options, specs, "
        "warranty. Take the id from the page context or an earlier result. Not for searching.",
        GetProductArgs,
        *_same("get_product"),
    ),
    Facade(
        "compare_products",
        "Compare 2 to 4 products on the criteria that matter to the visitor and show the table: "
        "verified facts in order, unknown values said to be unknown.",
        CompareProductsArgs,
        *_same("compare_products"),
    ),
    Facade(
        "get_policy",
        "The shop's own policies and FAQ on a topic: delivery and fees, returns, warranty, "
        "payment, discount codes, orders, privacy, common product questions. Use it before "
        "stating a policy fact or saying the shop has none.",
        GetPolicyArgs,
        *_same("get_policy"),
    ),
    Facade(
        "get_context",
        "Look up the shop's sections or brands, what is on the visitor's screen and in their "
        "cart now, or what you can do here, when the conversation does not already say it. "
        "Product facts come from the product tools.",
        GetContextArgs,
        *_same("get_context"),
    ),
    Facade(
        "open_page",
        "Take the visitor to a page of this shop when they ask to open, see or go to one. It only "
        "shows a page: nothing is added, bought or paid. To list, filter or sort products use "
        "discover_products.",
        OpenPageArgs,
        {"": frozenset({"open_page"})},
        _open_page,
    ),
    Facade(
        "presentation_action",
        "Control the product preview or the comparison that is already open: point at a spec or "
        "criterion while you explain it, show an image, a variant or a tab, step through the "
        "criteria, close it when asked. Nothing is added to the cart. Opening a preview is "
        "open_page with page quick_view.",
        PresentationActionArgs,
        {action: frozenset({tool}) for action, tool in (_PREVIEW | _COMPARISON).items()},
        _presentation,
    ),
    Facade(
        "get_cart",
        "What is in the visitor's cart now: items, quantities, subtotal.",
        GetCartArgs,
        *_same("get_cart"),
    ),
    Facade(
        "update_cart",
        "Change the visitor's cart when they ask. add: offers the exact product on a card with an "
        "Add button; it adds nothing yet. If it has options they have not chosen, ask first; "
        "after the offer ask once whether to add it. confirm_add: in their next turn, when they "
        "answer that question; the server checks their own words. Say it was added only when the "
        "result says added_to_cart: true. set_quantity, remove, swap_variant change a line "
        "already in the cart now. A quantity for something not named ('make it three', 'I want 3 "
        "of those'), when this conversation holds nothing it could mean, is about their cart: "
        "call get_cart before you answer; one line, set it; several, ask which. apply_coupon "
        "sends a code they gave and the shop decides. It "
        "never orders.",
        UpdateCartArgs,
        {
            "add": frozenset({"propose_add_to_cart"}),
            "confirm_add": frozenset({"confirm_add_to_cart"}),
            **dict.fromkeys(
                ("set_quantity", "remove", "swap_variant", "apply_coupon"),
                frozenset({"edit_cart"}),
            ),
        },
        _update_cart,
    ),
    Facade(
        "checkout",
        "When the visitor wants to finish the order, and again each time they agree to go on: "
        "opens the checkout one step at a time (products, details, payment, review) and gives the "
        "one question to ask, `ask`. It never places the order. Call it again after any change.",
        ReviewOrderArgs,
        *_same("review_order"),
    ),
    Facade(
        "fill_checkout",
        "Enter in the open checkout the delivery details they asked you to enter, or the payment "
        "they named. Only what they said, never a guess, never card details. It never places the "
        "order.",
        FillCheckoutArgs,
        *_same("fill_checkout"),
    ),
    Facade(
        "confirm_order",
        "Call only in the visitor's turn right after checkout review asked its question, when they "
        "answer it. The server checks their own words: an explicit confirmation places the order; "
        "anything unclear, late or changed does not. Say it is placed only when the result says "
        "placed: true.",
        ConfirmOrderArgs,
        *_same("confirm_order"),
    ),
    Facade(
        "order_support",
        "The visitor's own existing order. Needs from them the order number, the order key (in "
        "the confirmation email) and the billing email; never guess them, ask for what is "
        "missing. It cannot change, cancel or refund an order.",
        OrderSupportArgs,
        {action: frozenset({tool}) for action, tool in _ORDER_ACTIONS.items()},
        _order_support,
    ),
    Facade(
        "manage_preferences",
        "Remember or forget one lasting preference the visitor states about themselves (a brand, "
        "a budget, something to avoid, a size) for later visits. Not for this search alone; never "
        "personal details such as names, contacts or health.",
        ManagePreferencesArgs,
        {
            "remember": frozenset({"remember_preference"}),
            "forget": frozenset({"forget_preference"}),
        },
        _preferences,
    ),
)

# How the prompts and the handlers' hints name a tool, said in this surface's words.
_PHRASES = {
    "search_products": "discover_products",
    "propose_add_to_cart": "update_cart (action add)",
    "confirm_add_to_cart": "update_cart (action confirm_add)",
    "edit_cart": "update_cart",
    "review_order": "checkout",
    "open_quick_view": "open_page (page quick_view)",
    "open_product_page": "open_page (page product)",
    **{tool: f"presentation_action ({action})" for action, tool in _PREVIEW.items()},
    **{tool: f"presentation_action ({action})" for action, tool in _COMPARISON.items()},
    "lookup_order": "order_support (action lookup)",
    "check_return": "order_support (action check_return)",
    "request_return": "order_support (action request_return)",
    "remember_preference": "manage_preferences (action remember)",
    "forget_preference": "manage_preferences (action forget)",
}
_NAMES = re.compile(
    r"\b(" + "|".join(sorted(map(re.escape, _PHRASES), key=len, reverse=True)) + r")\b"
)


@dataclass(frozen=True)
class CompactSurface:
    facades: tuple[Facade, ...] = FACADES
    _by_name: dict[str, Facade] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_by_name", {f.name: f for f in self.facades})

    @property
    def version(self) -> str:
        raw = json.dumps(
            [
                [
                    f.name,
                    f.description,
                    sorted(f.actions),
                    sorted(f.unlisted),
                    flat_schema(f.args, {}),
                ]
                for f in self.facades
            ]
        )
        return "compact-" + hashlib.sha256(raw.encode()).hexdigest()[:8]

    def get(self, name: str) -> Facade | None:
        return self._by_name.get(name)

    def declarations(
        self, served: Sequence[ToolDeclaration], vocab: Mapping[str, Sequence[str]]
    ) -> list[ToolDeclaration]:
        """`served`: the internal tools this site and role offer. Those no facade reaches stay."""
        names = frozenset(d.name for d in served)
        reached = frozenset[str]().union(*(f.tools for f in self.facades))
        # Reached through open_page, which must be served itself.
        reached |= {"open_quick_view", "open_product_page"} if "open_page" in names else set()
        own = [d for f in self.facades if (d := f.declaration(names, vocab)) is not None]
        return own + [d for d in served if d.name not in reached]

    def phrase(self, text: str) -> str:
        """The same text with internal tool names said as this surface's tools."""
        return _NAMES.sub(lambda m: _PHRASES[m.group(1)], text)

    def content(self, content: dict[str, Any]) -> dict[str, Any]:
        """A tool result whose guidance (`hint`, `note`) names this surface's tools. Only
        those: product text and the visitor's own words are never rewritten."""
        said = {
            k: self.phrase(v)
            for k, v in content.items()
            if k in ("hint", "note") and isinstance(v, str)
        }
        return content | said


__all__ = ["FACADES", "CompactSurface", "Facade"]
