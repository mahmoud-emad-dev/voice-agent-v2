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
- after the reply (`on_reply`): the products the reply actually names, among the products
  verified in this turn or visible on the page, are highlighted as recommended. Highlights
  therefore follow what the agent said and never point at a product from an older page.

Nothing here knows selectors, scrolling or timing; the widget owns presentation.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from vagent.application.services.catalog import CatalogService, normalize
from vagent.domain.catalog import Product
from vagent.domain.events import (
    CartLineProposed,
    CartViewed,
    DocsSectionShown,
    DomainEvent,
    PageRequested,
    PolicyViewed,
    ProductsFound,
    ProductViewed,
    ReturnProposed,
)
from vagent.domain.page import PageState
from vagent.domain.ui_commands import (
    MAX_CARDS,
    GoToPage,
    HighlightProducts,
    HighlightSection,
    Navigate,
    OpenCart,
    ProductCard,
    ShowCartProposal,
    ShowProductPreview,
    ShowProducts,
    ShowReturnProposal,
    UICommand,
)

MAX_HIGHLIGHT = 4
_BRACKETS = re.compile(r"\s*\([^)]*\)\s*$")
_ID = re.compile(r"\b[A-Z]{2}-[A-Z]{2}-\d{3}\b")


@dataclass
class InteractionDispatcher:
    catalog: CatalogService | None  # None: a site without products (a help centre)
    currency: str
    page: PageState | None
    commands: list[UICommand] = field(default_factory=list)
    # Why each command was sent, aligned with `commands`: "event" (a verified DomainEvent)
    # or "reply_names" (the reply named verified or visible products: highlight only).
    sources: list[str] = field(default_factory=list)
    _shown: list[str] = field(default_factory=list)  # ids on the listing after this turn
    _found: list[str] = field(default_factory=list)  # ids verified by tools in this turn
    _highlighted: list[str] = field(default_factory=list)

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

    def on_reply(self, reply: str) -> list[UICommand]:
        """Highlight the verified or visible products the reply names."""
        if self.catalog is None:
            return []
        candidates = list(dict.fromkeys([*self._found, *self._shown]))
        named = mentioned(reply, [self.catalog.find(i) for i in candidates], self.catalog)
        if not named or named == self._highlighted:
            return []
        self._highlighted = named
        out: list[UICommand] = [HighlightProducts(product_ids=named, reason="recommended")]
        self.commands += out
        self.sources.append("reply_names")
        return out

    def _for_event(self, event: DomainEvent) -> list[UICommand]:
        match event:
            case ProductsFound(total=0):
                return []  # an empty result leaves the page as it is
            case ProductsFound():
                self._found += event.product_ids
                self._shown = list(event.product_ids)
                return [
                    ShowProducts(
                        search=event.search,
                        product_ids=event.product_ids,
                        total=event.total,
                        category_name=self._category_name(event.search.category),
                        cards=[self._card(pid) for pid in event.product_ids[:MAX_CARDS]],
                    )
                ]
            case ProductViewed(product_id=pid):
                self._found.append(pid)
                if self.page and self.page.product and self.page.product.id == pid:
                    return []  # the visitor is on its page already
                if pid in self._shown:
                    referenced = list(dict.fromkeys([*self._highlighted, pid]))[-MAX_HIGHLIGHT:]
                    self._highlighted = referenced
                    return [HighlightProducts(product_ids=referenced, reason="referenced")]
                return [ShowProductPreview(**self._card(pid).model_dump())]
            case CartViewed():
                return [OpenCart()]
            case PolicyViewed(topic=topic):
                # The answer is in the reply; the shop's own page for it, if it has one, is
                # opened beside it (the host knows its pages; one without simply declines).
                return [Navigate(page="policy", topic=topic)]
            case DocsSectionShown(path=path, section=section):
                if self.page and self.page.route == path:
                    return [HighlightSection(section=section)] if section else []
                return [GoToPage(path=path, section=section)]
            case PageRequested():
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

    def _category_name(self, slug: str | None) -> str | None:
        assert self.catalog is not None  # only catalog tools find products
        return self.catalog.category_name(slug) if slug else None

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
