"""ToolSpec and the registry: what the model may request, and which handler serves it.

A spec holds the contract only: name, model-facing description, a Pydantic argument model,
authority class, capability group, the site data it needs and a timeout. Business logic
stays in the services the handlers call.

Authority classes (docs/AUTHORITY.md):
- read: facts from the shop (search, product, policy, cart). No confirmation.
- ui: a semantic page interaction (focus a product, open a view). No state changes.
- proposal: prepares an exact offer (a cart line) the visitor must confirm by a click.
- memory: stores or deletes one of the visitor's own preferences (application/memory: only
  what the visitor's message states counts as stated; nothing on the page or in the shop).
- edit: changes the shopper's own cart, or places the order the visitor's own words confirmed.

The schema the model sees is flat and small, built here from the argument model: optional
fields are simply not required (no null unions), bounded fields are enums, and some enums
come from the site's own data (its categories, policy topics), so a declaration is per site.
"""

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import NoneType, UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel

from vagent.application.cart import CartService
from vagent.application.checkout import CheckoutService
from vagent.application.memory import VisitorMemory
from vagent.application.ports import (
    CommercePort,
    StorefrontDataPort,
    ToolDeclaration,
    WorkflowPort,
)
from vagent.application.retrieval.service import SiteRetrieval
from vagent.application.services.catalog import CatalogService
from vagent.application.services.docs import DocsService
from vagent.application.services.knowledge import KnowledgeService
from vagent.domain.catalog import PolicyBook
from vagent.domain.events import DomainEvent
from vagent.domain.picks import PickBook
from vagent.domain.reviews import ReviewBook
from vagent.domain.sessions import Session

# edit: a reversible change to the shopper's own shop cart; also confirm_order, which places an
# order only when the visitor's own words confirm it.
Authority = Literal["read", "ui", "proposal", "edit", "memory"]
Group = Literal["catalog", "policy", "cart", "navigation", "memory", "docs"]
# visitor_memory: a known visitor and a memory store (not for evaluations without one).
# docs: the site's own help pages (a documentation site).
SiteData = Literal[
    "catalog",
    "policies",
    "cart",
    "visitor_memory",
    "shop",
    "returns",
    "docs",
    "orders",
    "knowledge",
]
# knowledge: the site has a reviewed knowledge book (its data folder's knowledge.json).
# returns: the site takes return requests (a shop that records them, a workflow engine).
# orders: the agent may take the order (the site's guided checkout); a site whose own cart
# and checkout pages take it (`checkout = "host"`) never offers the model the order tools.


@dataclass(frozen=True)
class Skill:
    """Guidance for one kind of conversation, read on demand (get_context). Site data: it says
    how to answer, never a fact, a permission or a tool the site does not have."""

    skill_id: str
    summary: str  # one line: when to read it
    text: str
    version: str


@dataclass(frozen=True)
class ToolContext:
    """What a handler may use for one turn: the site's data and the visitor's session."""

    site_id: str
    session: Session
    lang: Literal["ar", "en"]  # the language for localized fields in results
    # The visitor's message this turn: hard constraints it states are kept even when the
    # model leaves them out of a search (tools/shop.py).
    message: str = ""
    catalog: CatalogService | None = None
    policies: PolicyBook | None = None
    cart: CartService | None = None  # proposals only: confirming is the visitor's click
    # Ranks free-text requests (products, policy questions); None: catalog word matching.
    retrieval: SiteRetrieval | None = None
    memory: VisitorMemory | None = None
    # The site's shop backend (commerce sites): prices and stock are checked with it.
    commerce: CommercePort | None = None
    shop_cart: str | None = field(default=None, repr=False)  # the shopper's cart token
    docs: DocsService | None = None  # the site's help pages
    returns: WorkflowPort | None = None  # return requests, when the site takes them
    storefront: StorefrontDataPort | None = None  # the shop's published JSON (comparisons)
    checkout: CheckoutService | None = None  # the guided checkout: a spoken order confirmation
    orders: bool = True  # the site's checkout is the guided one (Site.checkout), see SiteData
    asr_confidence: float | None = None  # speech recognition's confidence in `message`, if known
    reviews: ReviewBook | None = None  # the shop's attributed review research on product pairs
    picks: PickBook | None = None  # the store specialists' picks per kind and use
    skills: Mapping[str, Skill] = field(default_factory=dict, repr=False)  # by id
    knowledge: KnowledgeService | None = None  # researched advice, comparisons and findings
    # A budget a search in this turn already applied, per category ("" for none): a later
    # search for the same kind in the same turn keeps it when the model leaves it out.
    budgets: dict[str, tuple[float | None, float | None]] = field(
        default_factory=dict, compare=False, repr=False
    )

    # Products whose quick view was asked open earlier in this turn: the page state reports
    # an open preview only after the browser shows it, so a call in the next round passes.
    opened_previews: set[str] = field(default_factory=set, compare=False, repr=False)
    # Cart lines offered, added or changed earlier in this turn: the visitor is still shopping,
    # so a review in the same turn reads the order but does not open the checkout.
    cart_changed: set[str] = field(default_factory=set, compare=False, repr=False)

    def has(self, data: SiteData) -> bool:
        present = {
            "catalog": self.catalog,
            "policies": self.policies,
            "cart": self.cart,
            "visitor_memory": self.memory,
            "shop": self.commerce,  # a real shop backend: orders, the shop's own cart
            "docs": self.docs,
            "knowledge": self.knowledge,
            "returns": self.returns,
            "orders": True if self.orders else None,
        }
        return present[data] is not None


@dataclass(frozen=True)
class ToolOutput:
    """A verified result: `result` is what the model reads (compact, typed); `events` are
    the facts it establishes, which drive the page (InteractionDispatcher)."""

    result: BaseModel
    events: tuple[DomainEvent, ...] = ()
    # For the turn record only, never the model: e.g. the retrieval trace and evidence pack.
    trace: dict[str, Any] | None = None


Handler = Callable[[Any, ToolContext], Awaitable[ToolOutput]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args: type[BaseModel]
    authority: Authority
    group: Group
    handler: Handler
    requires: frozenset[SiteData] = frozenset()
    timeout_s: float = 2.0
    # The limit instead when the call waits on a live shop (ToolContext.commerce): a cart
    # add there reads the offer, writes the line and reads the cart back. Not counted as slow
    # work by the execution policy, which reads `timeout_s`: cart and order steps stay with
    # the model the visitor is talking to.
    shop_timeout_s: float | None = None

    def limit_s(self, live_shop: bool) -> float:
        """How long one call may take."""
        return self.shop_timeout_s if live_shop and self.shop_timeout_s else self.timeout_s

    def declaration(self, vocab: Mapping[str, Sequence[str]]) -> ToolDeclaration:
        return ToolDeclaration(self.name, self.description, flat_schema(self.args, vocab))


@dataclass(frozen=True)
class ToolRegistry:
    specs: tuple[ToolSpec, ...]
    _by_name: dict[str, ToolSpec] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        by_name = {spec.name: spec for spec in self.specs}
        if len(by_name) != len(self.specs):
            raise ValueError("duplicate tool names")
        object.__setattr__(self, "_by_name", by_name)

    def get(self, name: str) -> ToolSpec | None:
        return self._by_name.get(name)

    def __add__(self, other: ToolRegistry) -> ToolRegistry:
        return ToolRegistry(self.specs + other.specs)

    def only(self, names: Sequence[str]) -> ToolRegistry:
        """A smaller tool set (e.g. for the tool-count experiment); unknown names fail."""
        return ToolRegistry(tuple(self._by_name[name] for name in names))

    def declarations(
        self, available: set[SiteData], vocab: Mapping[str, Sequence[str]]
    ) -> list[ToolDeclaration]:
        """The tools a site can serve, as the model sees them."""
        return [s.declaration(vocab) for s in self.specs if s.requires <= available]

    def version(self, vocab: Mapping[str, Sequence[str]]) -> str:
        """A hash of every declaration: tool descriptions are prompt, so they are versioned."""
        decls = [
            [d.name, d.description, d.parameters]
            for d in (s.declaration(vocab) for s in self.specs)
        ]
        raw = json.dumps(decls, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(raw.encode()).hexdigest()[:12]


_JSON_TYPES: dict[type, str] = {str: "string", int: "integer", float: "number", bool: "boolean"}


def flat_schema(model: type[BaseModel], vocab: Mapping[str, Sequence[str]]) -> dict[str, Any]:
    """A flat JSON Schema object for a model of scalar fields.

    `json_schema_extra={"vocab": key}` on a field makes it an enum of `vocab[key]`; `{"ask":
    True}` asks the model for it in every call, though a call without it is still valid.
    Field descriptions and numeric bounds are kept; everything else Pydantic would emit
    (titles, null unions, $defs) is left out, because every provider reads this subset.
    """
    properties: dict[str, Any] = {}
    required: list[str] = []
    for name, info in model.model_fields.items():
        annotation = info.annotation
        if get_origin(annotation) in (Union, UnionType):
            annotation = next(a for a in get_args(annotation) if a is not NoneType)
        if get_origin(annotation) is Annotated:  # a constrained scalar, e.g. a criterion key
            annotation = get_args(annotation)[0]
        prop: dict[str, Any]
        if get_origin(annotation) is Literal:
            values = list(get_args(annotation))
            prop = {"type": _JSON_TYPES[type(values[0])], "enum": values}
        elif annotation in _JSON_TYPES:
            prop = {"type": _JSON_TYPES[annotation]}
        else:
            raise TypeError(f"{model.__name__}.{name}: tool arguments must be flat scalars")
        extra = info.json_schema_extra if isinstance(info.json_schema_extra, dict) else {}
        key = extra.get("vocab")
        if isinstance(key, str) and vocab.get(key):
            prop["enum"] = list(vocab[key])
        if info.description:
            prop["description"] = info.description
        for meta in info.metadata:
            for attr, schema_key in (("ge", "minimum"), ("le", "maximum")):
                if getattr(meta, attr, None) is not None:
                    prop[schema_key] = getattr(meta, attr)
        properties[name] = prop
        if info.is_required() or extra.get("ask"):
            required.append(name)
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema
