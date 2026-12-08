"""InteractionDispatcher: verified events -> allow-listed UICommands (dispatcher B).

Dispatcher A is the ToolRunner (model -> tool). This one never sees model output as an
instruction: it maps DomainEvents, plus the page the visitor reported, to semantic
commands, the same way for every model. One dispatcher serves one turn, in two moments:

- after each tool call (`on_events`), so the page moves while the answer is still coming:
  a search shows its filters, order and products, its first products also as chat cards;
  a product looked up is highlighted if it is on screen, or shown as a preview card if
  not; a cart read opens the cart;
- a help section shown (DocsSectionShown) opens its page, or frames the section when the
  visitor is on that page already;
- a page the visitor asked for (PageRequested) is shown: product, quick view, category,
  cart, checkout or home (`navigate`);
- a search is shown on the site's own listing when its filters and order can express it
  (match_policy "filter"), else as exactly its products in its order ("exact_ids"): a search
  by words, an unsupported filter or order, or a specific recommendation;
- the turn's recommendation set (`recommended`) is the products the reply named, in reply
  order, else the search's results in their order: "the second one" means that order;
- Gemini Live receives recommendation candidates with the search. Only the widget can
  align them to playback. Text turns use reply names, else this turn's search results in
  order (a reply that names none still shows them); never on category browse.

Nothing here knows selectors, scrolling or timing; the widget owns presentation.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic import TypeAdapter

from vagent.application.services.catalog import CatalogService, normalize
from vagent.domain.catalog import Product
from vagent.domain.events import (
    MAX_CUE_PRODUCTS,
    CartEdited,
    CartLineProposed,
    CartViewed,
    ComparisonFocused,
    ComparisonMoved,
    ComparisonShown,
    DocsSectionShown,
    DomainEvent,
    OrderPlaced,
    OrderReviewRequested,
    PageRequested,
    PolicyViewed,
    ProductCue,
    ProductsFound,
    ProductViewed,
    QuickViewRequested,
    ReturnProposed,
    SearchFilters,
)
from vagent.domain.page import PageState
from vagent.domain.ui_commands import (
    MAX_CARDS,
    MAX_HIGHLIGHT,
    CloseComparison,
    FocusCriterion,
    GoToPage,
    HighlightProducts,
    HighlightSection,
    Navigate,
    NextComparisonCriterion,
    OpenCart,
    ProductCard,
    QuickViewCommand,
    ShowCartProposal,
    ShowComparison,
    ShowProductPreview,
    ShowProducts,
    ShowReturnProposal,
    UICommand,
)

# What a storefront listing is assumed to filter and sort by when its host declares nothing.
DEFAULT_FILTERS = frozenset({"category", "brand", "min_price", "max_price", "in_stock", "on_sale"})
DEFAULT_SORTS = frozenset({"featured", "price_asc", "price_desc", "newest"})

_BRACKETS = re.compile(r"\s*\([^)]*\)\s*$")
_ID = re.compile(r"\b[A-Z]{2}-[A-Z]{2}-\d{3}\b")
_QUICK_VIEW: TypeAdapter[QuickViewCommand] = TypeAdapter(QuickViewCommand)


@dataclass
class InteractionDispatcher:
    catalog: CatalogService | None  # None: a site without products (a help centre)
    currency: str
    page: PageState | None
    live_cues: bool = False
    commands: list[UICommand] = field(default_factory=list)
    # Why each command was sent, aligned with `commands`: "event" (a verified DomainEvent)
    # or "reply_names" (the reply named verified or visible products).
    sources: list[str] = field(default_factory=list)
    _shown: list[str] = field(default_factory=list)  # ids on the listing after this turn
    _found: list[str] = field(default_factory=list)  # ids verified by tools in this turn
    _highlighted: list[str] = field(default_factory=list)
    _results: list[str] = field(default_factory=list)  # this turn's last non-browse search
    _cues: dict[str, ProductCue] = field(default_factory=dict)
    _browse: bool = False
    _recommended: list[str] = field(default_factory=list)
    _offpage: list[str] = field(default_factory=list)  # looked up, shown as an exact listing
    _listing: ShowProducts | None = None
    _quick_view: bool = False
    _comparison: bool = False

    def __post_init__(self) -> None:
        if self.page and self.page.view != "product":
            self._shown = [item.id for item in self.page.visible]

    def on_events(self, events: Sequence[DomainEvent]) -> list[UICommand]:
        """Commands for one tool call's events; also kept in `commands`."""
        out: list[UICommand] = []
        for event in events:
            out += self._for_event(event)
        self.commands += out
        self.sources += ["event"] * len(out)
        return out

    def on_reply(self, reply: str, final: bool = False) -> list[UICommand]:
        """Highlight the verified or visible products the reply names; when it names none,
        the products this turn's search listed, in result order. Only the `final` reply
        falls back: a streamed prefix may name them later."""
        if (
            self.catalog is None
            or self._browse
            or self.live_cues
            or self._quick_view
            or self._comparison
            or (self.page and (self.page.quick_view or self.page.comparison) and not self._listing)
        ):
            return []
        candidates = list(dict.fromkeys([*self._found, *self._shown]))
        named = mentioned(reply, [self.catalog.find(i) for i in candidates], self.catalog)
        out: list[UICommand] = []
        listing = self._listing
        # A streamed prefix can highlight early, but only the complete answer can replace
        # the search listing with the complete recommendation in the order it was named.
        if (
            final
            and named
            and listing
            and self.page
            and self.page.capabilities
            and self.page.capabilities.exact_ids
            and (listing.match_policy != "exact_ids" or listing.product_ids != named)
        ):
            out.append(
                self._show_products(listing.search, named, len(named), match_policy="exact_ids")
            )
            self._shown = named
        if final and not named and not self._highlighted:
            named = self._results[:MAX_HIGHLIGHT]
        if not named or (not out and named == self._highlighted):
            return []
        self._highlighted = self._recommended = named
        out.append(
            HighlightProducts(
                product_ids=named, products=[self._cue(pid) for pid in named], reason="recommended"
            )
        )
        self.commands += out
        self.sources.extend(["reply_names"] * len(out))
        return out

    def _for_event(self, event: DomainEvent) -> list[UICommand]:
        match event:
            case ComparisonShown(comparison=comparison):
                self._comparison = True
                return [ShowComparison(**comparison.model_dump())]
            case ComparisonFocused(target=target):
                return [FocusCriterion(**target.model_dump())]
            case ComparisonMoved(action="next_comparison_criterion", comparison_id=comparison_id):
                return [NextComparisonCriterion(comparison_id=comparison_id)]
            case ComparisonMoved(action="close_comparison", comparison_id=comparison_id):
                return [CloseComparison(comparison_id=comparison_id)]
            case QuickViewRequested():
                self._quick_view = True
                return [
                    _QUICK_VIEW.validate_python(
                        {
                            "type": event.action,
                            **event.model_dump(exclude={"kind", "action"}, exclude_none=True),
                        }
                    )
                ]
            case ProductsFound():
                self._browse = event.browse
                self._results = [] if event.browse else list(event.product_ids)
                if event.total == 0:
                    self._listing = None
                    return []  # an empty result leaves the page as it is
                if not event.browse:
                    self._recommended = event.product_ids[:MAX_HIGHLIGHT]
                self._found += event.product_ids
                self._shown = list(event.product_ids)
                self._cues.update((p.product_id, p) for p in event.products)
                self._listing = self._show_products(
                    event.search,
                    event.product_ids,
                    event.total,
                    browse=event.browse,
                    match_policy=self._match_policy(event),
                )
                out: list[UICommand] = [self._listing]
                if self.live_cues and self._listing.products:
                    candidates = self._listing.products[:MAX_HIGHLIGHT]
                    self._recommended = [p.product_id for p in candidates]
                    out.append(
                        HighlightProducts(
                            product_ids=[p.product_id for p in candidates],
                            products=candidates,
                            reason="recommended",
                        )
                    )
                return out
            case ProductViewed(product_id=pid):
                if (
                    self._quick_view
                    or self._comparison
                    or (self.page and (self.page.quick_view or self.page.comparison))
                ):
                    return []
                if event.product:
                    self._cues[pid] = event.product
                self._found.append(pid)
                if self._browse:
                    return []
                if self.page and self.page.product and self.page.product.id == pid:
                    return []  # the visitor is on its page already
                if pid in self._shown:
                    referenced = list(dict.fromkeys([*self._highlighted, pid]))[-MAX_HIGHLIGHT:]
                    self._highlighted = referenced
                    return [
                        HighlightProducts(
                            product_ids=referenced,
                            products=[self._cue(i) for i in referenced],
                            reason="referenced",
                        )
                    ]
                if self.page and self.page.capabilities and self.page.capabilities.exact_ids:
                    return self._show_offpage(pid)
                return [ShowProductPreview(**self._card(pid).model_dump())]
            case CartViewed():
                return [OpenCart()]
            case CartEdited():
                return [Navigate(page="guided_checkout", step="cart")]
            case OrderReviewRequested():
                return [Navigate(page="guided_checkout", step="review")]
            case OrderPlaced(order_id=order_id):
                return [Navigate(page="guided_checkout", step="placed", order_id=order_id)]
            case PolicyViewed(topic=topic):
                # The answer is in the reply; the shop's own page for it, if it has one, is
                # opened beside it (the host knows its pages; one without simply declines).
                return [Navigate(page="policy", topic=topic)]
            case DocsSectionShown(path=path, section=section):
                if self.page and self.page.route == path:
                    return [HighlightSection(section=section)] if section else []
                return [GoToPage(path=path, section=section)]
            case PageRequested():
                self._listing = None
                if event.page == "category":
                    self._browse = True
                if event.page == "product" and event.product_id:
                    self._found.append(event.product_id)
                return [
                    Navigate(
                        page=event.page,
                        product_id=event.product_id,
                        options=event.options,
                        category=event.category,
                    )
                ]
            case CartLineProposed():
                assert self.catalog is not None  # only catalog tools propose lines
                product = self.catalog.get(event.product_id)
                return [
                    ShowCartProposal(
                        proposal_id=event.proposal_id,
                        product_id=product.id,
                        name=product.name.en,
                        options=event.options,
                        quantity=event.quantity,
                        unit_price=event.unit_price,
                        currency=self.currency,
                        image=product.image,
                    )
                ]
            case ReturnProposed():
                return [
                    ShowReturnProposal(
                        workflow_id=event.workflow_id,
                        order_id=event.order_id,
                        item=event.item,
                        quantity=event.quantity,
                        reason=event.reason,
                    )
                ]
        return []

    def _show_offpage(self, pid: str) -> list[UICommand]:
        """A product the agent looked up that the page does not show: the visitor must see
        what is talked about, so the listing shows exactly the products looked up
        this turn, in that order, and the reply's words point at them in turn."""
        self._offpage = list(dict.fromkeys([*self._offpage, pid]))[-MAX_HIGHLIGHT:]
        ids = self._offpage
        self._shown = list(ids)
        self._highlighted = self._recommended = list(ids)
        cues = [self._cue(i) for i in ids]
        return [
            self._show_products(SearchFilters(), ids, len(ids), match_policy="exact_ids"),
            HighlightProducts(product_ids=ids, products=cues, reason="referenced"),
        ]

    def _show_products(
        self,
        search: SearchFilters,
        ids: list[str],
        total: int,
        *,
        match_policy: Literal["filter", "exact_ids"],
        browse: bool = False,
    ) -> ShowProducts:
        return ShowProducts(
            search=search,
            product_ids=ids,
            total=total,
            category_name=self._category_name(search.category),
            brand_name=self._brand_name(search.brand),
            browse=browse,
            match_policy=match_policy,
            cards=[] if browse else [self._card(pid) for pid in ids[:MAX_CARDS]],
            products=[] if browse else [self._cue(pid) for pid in ids[:MAX_CUE_PRODUCTS]],
        )

    @property
    def recommended(self) -> list[str]:
        """This turn's recommendation, in the agent's order; empty when it recommended none."""
        return list(self._recommended)

    def _match_policy(self, event: ProductsFound) -> Literal["filter", "exact_ids"]:
        """Use exact IDs for live candidates on capable hosts or for searches the host
        cannot express with filters and sort alone."""
        if event.browse:
            return "filter"
        caps = self.page.capabilities if self.page else None
        filters = set(caps.filters) if caps else DEFAULT_FILTERS
        sorts = set(caps.sorts) if caps else DEFAULT_SORTS
        used = {
            name
            for name, value in event.search.model_dump(exclude={"query", "sort"}).items()
            if value is not None and value is not False
        }
        sort = event.search.sort
        exact = (
            (self.live_cues and caps is not None and caps.exact_ids)
            or event.by_query
            or bool(event.search.query)
            or not used <= filters
            or (sort not in (None, "featured") and sort not in sorts)
        )
        # A site that cannot list given products gets its closest filter; the widget's ack
        # then names the products it did not list.
        return "exact_ids" if exact and (caps is None or caps.exact_ids) else "filter"

    def _category_name(self, slug: str | None) -> str | None:
        assert self.catalog is not None  # only catalog tools find products
        return self.catalog.category_name(slug) if slug else None

    def _brand_name(self, slug: str | None) -> str | None:
        assert self.catalog is not None  # only catalog tools find products
        return self.catalog.brand_name(slug) if slug else None

    def _cue(self, product_id: str) -> ProductCue:
        if product_id in self._cues:
            return self._cues[product_id]
        assert self.catalog is not None
        return self.catalog.product_cue(self.catalog.get(product_id))

    def _card(self, product_id: str) -> ProductCard:
        """A product's card facts, named in the language the visitor chose on the page."""
        assert self.catalog is not None  # only catalog tools find or view products
        product = self.catalog.get(product_id)
        return ProductCard(
            product_id=product.id,
            name=product.name.get(self.page.lang if self.page else "en"),
            price=product.price,
            regular_price=product.regular_price if product.on_sale else None,
            currency=self.currency,
            image=product.image,
            key=", ".join(product.key_specs[:2]) or None,
            in_stock=product.in_stock,
        )


def mentioned(reply: str, products: Sequence[Product | None], catalog: CatalogService) -> list[str]:
    """Ids of the products a reply names, in reply order, at most MAX_HIGHLIGHT.

    A product counts when its id, its full English or Arabic name, or its name without the
    brand appears (also without a trailing bracketed note);
    when one matched name contains another ("Galaxy S23 Ultra" vs "Galaxy S23"), only the
    longer one counts.
    """
    # normalize keeps dots for model numbers ("2.5"); a dot that ends a sentence goes.
    text = " " + re.sub(r"\.(?=\s|$)", " ", normalize(reply)) + " "
    ids = set(_ID.findall(reply.upper()))
    hits: list[tuple[int, str, str]] = []  # (position, id, matched name)
    for product in products:
        if product is None:
            continue
        pid = product.id
        name = normalize(product.name.en)
        brand = normalize(catalog.brand_name(product.brand))
        short = name[len(brand) :].strip() if name.startswith(brand) else ""
        # Replies often drop a trailing note in brackets: "... Connector (MFi)".
        base = normalize(_BRACKETS.sub("", product.name.en))
        base_short = base[len(brand) :].strip() if base.startswith(brand) else ""
        arabic = normalize(_BRACKETS.sub("", product.name.ar))  # e.g. "جوال Samsung ..."
        variants = [name, short, base, base_short, arabic]
        for variant in (v for v in dict.fromkeys(variants) if len(v) >= 4):
            if variant and (at := text.find(f" {variant} ")) >= 0:
                hits.append((at, pid, variant))
                break
        else:
            if pid in ids:
                hits.append((reply.upper().find(pid), pid, pid.lower()))
    names = [v for _, _, v in hits]
    kept = [h for h in hits if not any(h[2] != other and h[2] in other for other in names)]
    return list(dict.fromkeys(pid for _, pid, _ in sorted(kept)))[:MAX_HIGHLIGHT]
