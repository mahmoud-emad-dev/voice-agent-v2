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
- a search is shown on the site's own listing whenever its filters and order can
  express it (match_policy "filter", the native listing; the recommended products are
  framed inside it), else, as a last resort, as exactly its products in its order
  ("exact_ids"): search words, or a filter or order the host's listing
  cannot apply;
- a turn's search that only names one model ("add the Nano II 65W") waits for what the
  turn does with it: an offer, a quick view or a comparison shows the product itself, and the
  shop's page stays where the visitor left it. Anything else, the reply's first words
  included, shows the listing as usual: the visitor sees what is talked about;
- the turn's recommendation set (`recommended`) is the products the reply named, in reply
  order, else the search's results in their order: "the second one" means that order;
- Gemini Live receives recommendation candidates with the search. Only the widget can
  align them to playback. Text turns use reply names, else this turn's search results in
  order (a reply that names none still shows them); never on category browse.

Presentation mode (PageState.mode) picks the surface. ambient, compact and closed: the host
page (native listing, highlights on it). standard: the host page plus up to MAX_CARDS chat
cards. expanded: the Agentic Workspace covers the host page, so every product, quick view,
comparison, cart and checkout command is addressed to it (`surface="workspace"`, up to
MAX_WORKSPACE_CARDS cards) and nothing frames, scrolls or navigates the hidden page on its
own; a page the visitor asked for by name is still opened. Highlights there point only at
the workspace's own cards. The recommendation order is the same in every mode.

Nothing here knows selectors, scrolling or timing; the widget owns presentation.
"""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic import TypeAdapter

from vagent.application.services.catalog import CatalogService, normalize
from vagent.application.tools.price_words import price_words
from vagent.domain.catalog import Product
from vagent.domain.events import (
    MAX_CUE_ALIASES,
    MAX_CUE_PRODUCTS,
    CartEdited,
    CartLineProposed,
    CartViewed,
    CheckoutFilled,
    CheckoutStepShown,
    ComparisonFiltered,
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
from vagent.domain.page import CheckoutStep, PageState
from vagent.domain.ui_commands import (
    MAX_CARDS,
    MAX_HIGHLIGHT,
    MAX_WORKSPACE_CARDS,
    CartUpdated,
    CheckoutUpdated,
    CloseComparison,
    FilterComparison,
    FocusCriterion,
    GoToPage,
    HighlightProducts,
    HighlightSection,
    Navigate,
    NextComparisonCriterion,
    OpenCart,
    PreviousComparisonCriterion,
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
# What a spoken or written reply leaves off a shop's name, from its end: "زيفار رجالى 100 مل" is
# said "زيفار رجالي" or just "زيفار" (matched on normalized text).
_SIZE = re.compile(r"[\s,-]*\b\d+(?:\.\d+)?\s*(?:ml|g|gm|gram|مل|جم|جرام|غرام)$")
_FOR_WHOM = re.compile(r"\s+(?:for (?:men|women)|(?:ال|لل)?(?:رجالي|نسائي|رجال|نساء))$")
_KIND = re.compile(r"^عطر\s+|\s+(?:eau de (?:parfum|toilette)|edp|edt|perfume)$")
# The visitor asks to be shown something, on normalized text: the page then goes there at once,
# whatever the reply still asks ("خلينا نشوف", let's see, is not such a request).
_SHOW = re.compile(
    r"\b(?:show|open|browse|display|take me|go to|(?:want|like) to see|(?:can i|let me) see"
    r"|وريني|ورني|ورينا|اعرض\w*|افتح\w*|فرجني|ودني|خذني|اشوف|تصفح|اتصفح|وين|فين)\b"
)
_ID = re.compile(r"\b[A-Z]{2}-[A-Z]{2}-\d{3}\b")
_QUICK_VIEW: TypeAdapter[QuickViewCommand] = TypeAdapter(QuickViewCommand)
# Pages the expanded workspace shows itself; any other page asked for is the host's.
_WORKSPACE_PAGES = frozenset({"quick_view", "cart", "checkout", "guided_checkout"})


@dataclass
class InteractionDispatcher:
    catalog: CatalogService | None  # None: a site without products (a help centre)
    currency: str
    page: PageState | None
    live_cues: bool = False
    # Voice: the caller reports the reply's first sound (`on_speech`), so a named model's
    # listing can wait as in a typed turn. False: it is sent at once, as nothing would release it.
    speech_reported: bool = False
    asked: str = ""  # the visitor's words this turn, as far as they are known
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
    # On a browse, only these may be pointed at when the reply names them: what this turn's
    # searches returned, an earlier one's too (a navigation to a category has none).
    _browse_ids: list[str] = field(default_factory=list)
    _searched: list[str] = field(default_factory=list)  # every search result of this turn
    _recommended: list[str] = field(default_factory=list)
    _listing: ShowProducts | None = None
    _quick_view: bool = False
    _comparison: bool = False
    _cards: list[str] = field(default_factory=list)  # workspace cards sent this turn
    _held: list[UICommand] = field(default_factory=list)  # a listing not sent yet
    _broad: bool = False  # the held one is a whole category: the reply's words decide
    _choose: bool = False  # the held one is to recommend from: only what the reply names shows
    _chosen: list[str] = field(default_factory=list)  # what of it is shown so far
    # The listings of this turn's searches to recommend from: a site that cannot list given
    # products shows the one that holds the named ones.
    _offers: list[ShowProducts] = field(default_factory=list)
    _said: str = ""  # the reply so far
    _said_before: str = ""  # what of it came before the held search
    _before: list[str] = field(default_factory=list)  # what the page lists while one is held
    _cards_before: list[str] = field(default_factory=list)  # the same of the workspace's cards

    def __post_init__(self) -> None:
        # The host listing behind the workspace is not seen: nothing on it can be pointed at.
        if self.page and self.page.view != "product" and not self.workspace:
            self._shown = [item.id for item in self.page.visible]
        if self.workspace and self.page:  # cards still on the workspace from earlier turns
            self._cards = list(self.page.workspace_cards)

    @property
    def workspace(self) -> bool:
        """Whether this turn presents in the expanded workspace rather than on the host."""
        return self.page is not None and self.page.surface == "workspace"

    def on_events(self, events: Sequence[DomainEvent]) -> list[UICommand]:
        """Commands for one tool call's events; also kept in `commands`."""
        out: list[UICommand] = []
        for event in events:
            if isinstance(event, ProductsFound) and event.purpose == "inform":
                self._note(event)
                continue
            if self._held and self._choose and isinstance(event, ProductViewed):
                self._found.append(event.product_id)  # details of what may be recommended
                continue
            if self._held and self._broad and isinstance(event, ProductViewed):
                # Details read while choosing what to say: they wait for the reply's words too.
                self._held += self._for_event(event)
                continue
            if self._held:
                shows_it = isinstance(
                    event, CartLineProposed | QuickViewRequested | ComparisonShown
                )
                if shows_it or isinstance(event, ProductsFound):
                    found = list(self._found) if self._choose else None
                    self._drop_held()
                    if found is not None:  # the reply may recommend from both searches
                        self._found = found
                else:
                    out += self._release_held()
            before, cards = self._shown, list(self._cards)
            commands = self._for_event(event)
            choose = isinstance(event, ProductsFound) and self._to_choose_from(event)
            broad = isinstance(event, ProductsFound) and self._whole_category(event)
            if (
                choose
                or broad
                or (isinstance(event, ProductsFound) and self._names_one_model(event))
            ):
                self._held, self._before, self._chosen = commands, before, []
                if choose and self._listing:
                    self._offers.append(self._listing)
                self._cards_before = cards
                self._broad, self._choose, self._said_before = broad, choose, self._said
            else:
                out += commands
        self.commands += out
        self.sources += ["event"] * len(out)
        return out

    def _note(self, event: ProductsFound) -> None:
        """Products looked up only to know: nothing on the page changes, but "the first one"
        may still mean one of them."""
        self._searched = list(dict.fromkeys([*self._searched, *event.product_ids]))
        self._cues.update((p.product_id, p) for p in event.products)
        if event.product_ids:
            self._recommended = event.product_ids[:MAX_HIGHLIGHT]

    def _to_choose_from(self, event: ProductsFound) -> bool:
        """The listing waits for the products the reply names, where something will report the
        reply's words: the page lists exactly those when it can, the chat's cards always do."""
        waits = self.speech_reported or not self.live_cues
        return event.purpose == "recommend" and event.total > 0 and waits

    def _show_chosen(self, words: str, done: bool, final: bool) -> list[UICommand] | None:
        """The products the reply recommends, in its order, once two are named or it is all
        said; again with the rest at its end. None: it names none, the held listing decides."""
        assert self.catalog is not None  # only catalog tools find products
        found = [p for i in dict.fromkeys(self._found) if (p := self.catalog.find(i))]
        named = recommended_in(words, found, self.catalog, self.asked)
        if not named:
            return None
        if named == self._chosen or (len(named) < 2 and not done) or (self._chosen and not final):
            return []
        first = not self._chosen
        self._held, self._chosen = [], named
        self._cards = list(self._cards_before)
        self._browse, self._browse_ids = False, []
        self._results = self._recommended = named
        cards = [self._card(i) for i in named[:MAX_WORKSPACE_CARDS]]
        caps = self.page.capabilities if self.page else None
        out: list[UICommand] = []
        if self.workspace or caps is None or caps.exact_ids:
            self._shown = named
            made = self._show_products(SearchFilters(), named, len(named), match_policy="exact_ids")
            self._listing = made.model_copy(update={"cards": cards})
            out.append(self._listing)
        elif first:
            self._listing = self._listing_of(named).model_copy(update={"cards": cards})
            self._shown = list(self._listing.product_ids)
            out.append(self._listing)
        if self.live_cues:
            self._highlighted = named
            cue = self._highlight(named, "recommended")
            # The rest of the reply named more: the page stays, their cards come with the rings.
            out.append(cue if out else cue.model_copy(update={"cards": cards}))
        self.commands += out
        self.sources += ["event"] * len(out)
        return out

    def _listing_of(self, named: list[str]) -> ShowProducts:
        """Where the page cannot list given products: the search's own listing that holds most
        of the named ones, or the first one's section when they were only looked up. The named
        come first and never as a mere browse: the site must bring them onto its page (a gift
        section opened without the set the reply named)."""
        assert self.catalog is not None  # only catalog tools find products
        closest = max(self._offers, key=lambda o: len({*named} & {*o.product_ids}))
        if here := [i for i in named if i in closest.product_ids]:
            ids = list(dict.fromkeys([*here, *closest.product_ids]))
            return self._show_products(closest.search, ids, closest.total, match_policy="filter")
        section = self.catalog.get(named[0]).category
        here = [i for i in named if self.catalog.get(i).category == section]
        search = SearchFilters(category=section)
        return self._show_products(search, here, len(here), match_policy="filter")

    def on_speech(
        self, said: str | None = None, final: bool = False, done: bool = False
    ) -> list[UICommand]:
        """The reply is heard (or has ended, `final`): what waited is shown now. With its words
        so far (`said`), a whole category waits for the reply to name one of its products, and
        is not shown when the reply first asks something: the visitor has not chosen yet.
        `done`: all its words are here, though they may still be playing."""
        if said is not None:
            self._said = said
            if self._choose and (self._held or self._chosen):
                words = said.removeprefix(self._said_before)
                chosen = self._show_chosen(words, done or final, final)
                if chosen is not None:
                    return chosen
                if self._chosen or not final:
                    return []
                if re.search("[?؟]", words) and not _SHOW.search(normalize(self.asked)):
                    self._drop_held()
                    return []
            if self._held and self._broad and not _SHOW.search(normalize(self.asked)):
                words = said.removeprefix(self._said_before)
                question = re.search("[?؟]", words)
                if not self._names_found(words[: question.start()] if question else words):
                    if question:
                        self._drop_held()
                    if question or not final:
                        return []
        held = self._release_held()
        self.commands += held
        self.sources += ["event"] * len(held)
        return held

    def on_reply(self, reply: str, final: bool = False) -> list[UICommand]:
        """Highlight the verified or visible products the reply names; when it names none,
        the products this turn's search listed, in result order. Only the `final` reply
        falls back: a streamed prefix may name them later."""
        shown = self.on_speech(reply, final)
        if self._held and self._choose:
            return shown  # nothing to point at yet
        return shown + self._for_reply(reply, final)

    def _names_found(self, words: str) -> bool:
        assert self.catalog is not None  # only catalog tools find products
        return bool(mentioned(words, [self.catalog.find(i) for i in self._found], self.catalog))

    def _whole_category(self, event: ProductsFound) -> bool:
        """The search asks for a category and nothing else (no words, price, brand, use or order),
        or for nothing at all: the model looking around before it knows the need."""
        waits = self.speech_reported or not self.live_cues
        used = event.search.model_dump(exclude_none=True, exclude_defaults=True)
        if used.get("sort") == "featured":
            del used["sort"]
        return waits and not self.workspace and not event.by_query and set(used) <= {"category"}

    def _names_one_model(self, event: ProductsFound) -> bool:
        """The search's words are the first result's own name, with a model number in them, and
        nothing narrows it but its category or brand: a lookup, not a question about a range."""
        query = event.search.query
        waits = self.speech_reported or not self.live_cues
        if not query or not waits or self.workspace or event.browse or not event.products:
            return False
        narrowed = event.search.model_dump(
            exclude={"query", "sort", "category", "brand"}, exclude_defaults=True
        )
        first = event.products[0]
        name = set(normalize(f"{first.brand} {first.name} {first.name_ar or ''}").split())
        words = set(normalize(query).split())
        return not narrowed and words <= name and any(c.isdigit() for c in query)

    def _release_held(self) -> list[UICommand]:
        held, self._held = self._held, []
        return held

    def _drop_held(self) -> None:
        """The held listing is not needed: the page keeps what it lists, and the products it
        would have listed are not on it to be pointed at."""
        listed, self._held, self._listing = self._shown, [], None
        self._shown, self._results = self._before, []
        self._browse, self._browse_ids = False, []
        self._found = [pid for pid in self._found if pid not in listed or pid in self._shown]

    def _for_reply(self, reply: str, final: bool) -> list[UICommand]:
        if (
            self.catalog is None
            or self.live_cues
            or self._quick_view
            or self._comparison
            or (self.page and (self.page.quick_view or self.page.comparison) and not self._listing)
        ):
            return []
        if self._browse:
            # Products named from a browse's own results are pointed at (with their cards);
            # a browse whose reply names none of them lights nothing.
            candidates = self._browse_ids
        else:
            candidates = list(dict.fromkeys([*self._found, *self._shown]))
        named = self._chosen or mentioned(
            reply, [self.catalog.find(i) for i in candidates], self.catalog
        )
        out: list[UICommand] = []
        # The listing stays the shop's own: the named products are framed inside it.
        if final and not named and not self._highlighted:
            named = self._results[:MAX_HIGHLIGHT]
        if self.workspace:  # only the workspace's own cards can be pointed at
            named = [pid for pid in named if pid in self._cards]
        if not named:
            return []
        # What the reply recommends is the agent's list even when its products were already
        # pointed at (a get_product call highlights them as referenced): else the list stayed
        # the search's first three, and "the second" became a product never recommended.
        self._recommended = named
        if not out and named == self._highlighted:
            return []
        self._highlighted = named
        highlight = self._highlight(named, "recommended")
        carded = {c.product_id for c in self._listing.cards} if self._listing else set()
        said = self._chosen or mentioned(reply, [self.catalog.find(i) for i in named], self.catalog)
        if self._listing and not self.workspace and said == named and not set(named) <= carded:
            highlight = highlight.model_copy(update={"cards": [self._card(i) for i in named]})
        out.append(highlight)
        self.commands += out
        self.sources.extend(["reply_names"] * len(out))
        return out

    def _for_event(self, event: DomainEvent) -> list[UICommand]:
        match event:
            case ComparisonShown(comparison=comparison):
                self._comparison = True
                pair = list(comparison.product_ids)
                self._shown = self._recommended = self._found = pair
                listing: list[UICommand] = []
                # Searches this turn that only found the compared products by name must not
                # leave their listings behind the comparison: the listing becomes the pair.
                if self._listing and not self.workspace and self._listing.product_ids != pair:
                    self._listing = self._show_products(
                        SearchFilters(), pair, len(pair), match_policy="exact_ids"
                    )
                    listing.append(self._listing)
                return [*listing, ShowComparison(**comparison.model_dump(), surface=self._surface)]
            case ComparisonFocused(target=target):
                return [FocusCriterion(**target.model_dump(), surface=self._surface)]
            case ComparisonFiltered(target=target):
                return [FilterComparison(**target.model_dump(), surface=self._surface)]
            case ComparisonMoved(action="next_comparison_criterion", comparison_id=comparison_id):
                return [NextComparisonCriterion(comparison_id=comparison_id, surface=self._surface)]
            case ComparisonMoved(
                action="previous_comparison_criterion", comparison_id=comparison_id
            ):
                return [
                    PreviousComparisonCriterion(comparison_id=comparison_id, surface=self._surface)
                ]
            case ComparisonMoved(action="close_comparison", comparison_id=comparison_id):
                return [CloseComparison(comparison_id=comparison_id, surface=self._surface)]
            case QuickViewRequested():
                self._quick_view = True
                return [
                    _QUICK_VIEW.validate_python(
                        {
                            "type": event.action,
                            **event.model_dump(exclude={"kind", "action"}, exclude_none=True),
                            "surface": self._surface,
                        }
                    )
                ]
            case ProductsFound():
                self._browse = event.browse
                self._results = [] if event.browse else list(event.product_ids)
                self._searched = list(dict.fromkeys([*self._searched, *event.product_ids]))
                self._browse_ids = list(self._searched) if event.browse else []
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
                if self.live_cues and event.product_ids:
                    candidates = event.product_ids[:MAX_HIGHLIGHT]
                    if self.workspace:
                        candidates = [pid for pid in candidates if pid in self._cards]
                    if candidates and event.browse:
                        # Name cues only: what the voice names of the listing lights.
                        cue = self._highlight(candidates, "recommended")
                        out.append(cue.model_copy(update={"paced": False}))
                    elif candidates:
                        self._recommended = candidates
                        out.append(self._highlight(candidates, "recommended"))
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
                if self.workspace:
                    return self._workspace_card(pid)
                if self.page and self.page.product and self.page.product.id == pid:
                    return []  # the visitor is on its page already
                if pid in self._shown:
                    referenced = list(dict.fromkeys([*self._highlighted, pid]))[-MAX_HIGHLIGHT:]
                    self._highlighted = referenced
                    return [self._highlight(referenced, "referenced")]
                if self.page and self.page.capabilities and self.page.capabilities.exact_ids:
                    return []  # facts read to answer: the page moves for what is asked or advised
                return [ShowProductPreview(**self._card(pid).model_dump())]
            case CartViewed():
                return [OpenCart(surface=self._surface)]
            case CartEdited(action=action, name=name, quantity=quantity, product_id=pid):
                # A notice, never the checkout or another widget mode.
                notice = CartUpdated(action=action, name=name, quantity=quantity, product_id=pid)
                if not self._checkout_open:
                    return [notice]
                # The open checkout shows the shop's newest order too (it re-reads it).
                changed = ["coupon"] if action == "apply_coupon" else []
                return [notice, CheckoutUpdated(changed=changed)]
            case OrderReviewRequested():
                if self._checkout_open:
                    # Open already: a new read-out refreshes it in place, never opens it again.
                    return [CheckoutUpdated(step="review")]
                return [Navigate(page="guided_checkout", step="review", surface=self._surface)]
            case CheckoutStepShown(step=step):
                if self._checkout_open:
                    return [CheckoutUpdated(step=step)]
                return [Navigate(page="guided_checkout", step=step, surface=self._surface)]
            case CheckoutFilled(fields=fields, payment=payment, pay_as=pay_as):
                changed = [f"field:{name}" for name in fields]
                if payment:
                    changed.append("payment")
                if self._checkout_open:
                    return [CheckoutUpdated(changed=changed, pay_as=pay_as)]
                at: CheckoutStep = "shipping" if fields else "payment"
                return [Navigate(page="guided_checkout", step=at, surface=self._surface)]
            case OrderPlaced(order_id=order_id):
                return [
                    Navigate(
                        page="guided_checkout",
                        step="placed",
                        order_id=order_id,
                        surface=self._surface,
                    )
                ]
            case PolicyViewed(topic=topic, show_page=show_page):
                # The answer is in the reply. The shop's own page for it opens only when the
                # visitor asked to see it: a warranty question while looking at a product
                # leaves them on that product (the host knows its pages; one without simply
                # declines). Not behind the workspace: the visitor would not see it.
                if not show_page or self.workspace:
                    return []
                return [Navigate(page="policy", topic=topic)]
            case DocsSectionShown(path=path, section=section):
                if self.workspace:
                    return []  # the answer is in the reply; the page behind stays put
                if self.page and self.page.route == path:
                    return [HighlightSection(section=section)] if section else []
                return [GoToPage(path=path, section=section)]
            case PageRequested():
                self._listing = None
                if event.page == "category":
                    self._browse, self._browse_ids = True, []
                if event.page == "product" and event.product_id:
                    self._found.append(event.product_id)
                # Asked for by name: opened even from the workspace. Quick view, cart and
                # checkout have workspace forms; other pages are the host's (the widget
                # leaves the workspace to show them).
                inside = self.workspace and event.page in _WORKSPACE_PAGES
                return [
                    Navigate(
                        page=event.page,
                        product_id=event.product_id,
                        options=event.options,
                        category=event.category,
                        surface="workspace" if inside else "host",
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

    @property
    def _checkout_open(self) -> bool:
        """The widget reports its guided checkout open, on a step before the order is placed."""
        checkout = self.page.checkout if self.page else None
        return bool(checkout and checkout.open and checkout.step != "placed")

    @property
    def _surface(self) -> Literal["host", "workspace"]:
        return "workspace" if self.workspace else "host"

    def _highlight(
        self, ids: list[str], reason: Literal["recommended", "referenced"]
    ) -> HighlightProducts:
        return HighlightProducts(
            product_ids=ids,
            products=[self._cue(i) for i in ids],
            reason=reason,
            surface=self._surface,
        )

    def _workspace_card(self, pid: str) -> list[UICommand]:
        """A product looked up while the workspace is open: pointed at if its card is
        there, else added as a card (never a host listing behind the workspace)."""
        if pid in self._cards:
            referenced = list(dict.fromkeys([*self._highlighted, pid]))[-MAX_HIGHLIGHT:]
            self._highlighted = referenced
            return [self._highlight(referenced, "referenced")]
        if len(self._cards) >= MAX_HIGHLIGHT:
            return []
        self._cards.append(pid)
        self._recommended = list(dict.fromkeys([*self._recommended, pid]))[-MAX_HIGHLIGHT:]
        return [ShowProductPreview(**self._card(pid).model_dump(), surface="workspace")]

    def _show_products(
        self,
        search: SearchFilters,
        ids: list[str],
        total: int,
        *,
        match_policy: Literal["filter", "exact_ids"],
        browse: bool = False,
    ) -> ShowProducts:
        if self.workspace:  # the workspace shows the products as cards, browse included
            cards = [self._card(pid) for pid in ids[:MAX_WORKSPACE_CARDS]]
            self._cards = list(dict.fromkeys([*self._cards, *(c.product_id for c in cards)]))
        else:
            cards = [] if browse else [self._card(pid) for pid in ids[:MAX_CARDS]]
        return ShowProducts(
            search=search,
            product_ids=ids,
            total=total,
            category_name=self._category_name(search.category),
            brand_name=self._brand_name(search.brand),
            browse=browse,
            match_policy=match_policy,
            cards=cards,
            surface=self._surface,
            products=[] if browse else [self._cue(pid) for pid in ids[:MAX_CUE_PRODUCTS]],
        )

    @property
    def recommended(self) -> list[str]:
        """This turn's recommendation, in the agent's order; empty when it recommended none."""
        return list(self._recommended)

    def _match_policy(self, event: ProductsFound) -> Literal["filter", "exact_ids"]:
        """The native listing whenever the host can express the search with its own filters
        and order; exact IDs for search words and anything else it cannot."""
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
        # Search words: the agent's retrieval (synonyms, both languages, the visitor's
        # words) is not the host's literal word search, which listed "0 products" for
        # results the agent had found. Only what the host's filters express stays native.
        words = bool(event.by_query or event.search.query)
        exact = (
            words or not used <= filters or (sort not in (None, "featured") and sort not in sorts)
        )
        # A site that cannot list given products gets its closest filter; the widget's ack
        # then names the products it did not list.
        return "exact_ids" if exact and (caps is None or caps.exact_ids) else "filter"

    def _category_name(self, slug: str | None) -> str | None:
        assert self.catalog is not None  # only catalog tools find products
        if not slug:
            return None
        names = [self.catalog.category_name(s) or s for s in slug.split(",")]
        return ",".join(names)

    def _brand_name(self, slug: str | None) -> str | None:
        assert self.catalog is not None  # only catalog tools find products
        return self.catalog.brand_name(slug) if slug else None

    def _cue(self, product_id: str) -> ProductCue:
        assert self.catalog is not None
        cue = self._cues.get(product_id) or self.catalog.product_cue(self.catalog.get(product_id))
        product = self.catalog.find(product_id)
        # What a voice says for it, so the widget lights it on its words too (one name shared by
        # two products of a set lights neither there).
        said = [n for n in _short_names(product) if n not in cue.aliases] if product else []
        return cue.model_copy(update={"aliases": (*cue.aliases, *said)[:MAX_CUE_ALIASES]})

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


def _short_names(product: Product) -> list[str]:
    """A product's names without their size, then also without whom it is for, and without the
    kind of perfume ("Blue Hour Eau de Parfum") where two words are left: one word alone may be
    a scent the reply describes."""
    out: list[str] = []
    for name in (product.name.en, product.name.ar):
        full = normalize(_BRACKETS.sub("", name))
        sizeless = _SIZE.sub("", full).strip()
        whom = _FOR_WHOM.sub("", sizeless).strip()
        out += [n for n in (sizeless, whom) if n != full]
        if " " in (bare := _KIND.sub("", whom).strip()) and bare != whom:
            out.append(bare)
    return list(dict.fromkeys(out))


def recommended_in(
    reply: str, products: Sequence[Product], catalog: CatalogService, asked: str
) -> list[str]:
    """The products a reply recommends, in its order: those it names, and those whose own price
    it says. A voice spells a model its own way ("هونر ماجيك 8 برو"), never its price."""
    at = dict(reversed(_mentions(reply, products, catalog)))  # the first place of each
    text = f" {_plain_numbers(reply)} "
    visitor = f" {_plain_numbers(asked)} "
    brands = {p.id: _brand_spots(p, text, catalog) for p in products}
    for p in products:
        said = [
            f"{p.price:g}",
            *(_plain_numbers(price_words(p.price, lang)) for lang in ("ar", "en")),
        ]
        # The visitor's own budget tells nothing.
        if any(f" {s} " in visitor for s in said):
            continue
        rivals = [brands[o.id] for o in products if o.price == p.price and o.id != p.id]
        spots = [
            m.start()
            for s in said
            for m in re.finditer(rf"(?<!\w)[بول]?{re.escape(s)}(?!\w)", text)
            if _nearest(brands[p.id], rivals, m.start())
        ]
        if spots:
            at[p.id] = min(*spots, at.get(p.id, spots[0]))
    return sorted(at, key=lambda pid: at[pid])[:MAX_HIGHLIGHT]


def _brand_spots(product: Product, text: str, catalog: CatalogService) -> list[int]:
    """Where a reply (`_plain_numbers`) says the product's brand."""
    cue = catalog.product_cue(product)
    names = {_plain_numbers(b).strip() for b in (cue.brand, *cue.brand_aliases)} - {""}
    return [m.start() for b in names for m in re.finditer(rf"(?<!\w){re.escape(b)}(?!\w)", text)]


def _nearest(own: list[int], rivals: list[list[int]], price: int) -> bool:
    """Whether a price said at `price` is this product's: it alone has that price, or its brand
    is the last one said before it ("Xiaomi ... 89, and the Apple one, 89 too")."""
    if not rivals:
        return True
    before = max((at for at in own if at < price), default=-1)
    return before > max((at for spots in rivals for at in spots if at < price), default=-1)


def _plain_numbers(text: str) -> str:
    """Normalized, with "3,699" and "٣٬٦٩٩" as 3699, no mark stuck to a word, and "ثلاثمية" as
    speech recognition also writes it ("تلاتمية"), and "سبعمئة" or "سبعمائة" as "سبعمية"."""
    digits = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٬", "0123456789,"))
    digits = re.sub(r"(?<=\d),(?=\d{3})", "", digits)
    words = re.sub(r"[^\w.]+|\.(?!\d)", " ", normalize(digits)).replace("ث", "ت")
    return re.sub(r"م(?:ا?ئ|اي)ه\b", "ميه", words)  # noqa: RUF001


def mentioned(reply: str, products: Sequence[Product | None], catalog: CatalogService) -> list[str]:
    """Ids of the products a reply names, in reply order, at most MAX_HIGHLIGHT.

    A product counts when its id, its full English or Arabic name, or its name without the
    brand appears (also without a trailing bracketed note);
    when one matched name contains another ("Galaxy S23 Ultra" vs "Galaxy S23"), only the
    longer one counts. Its name without the size, or without "for men / women", counts too
    when no other of `products` is called the same.
    """
    return list(dict.fromkeys(pid for pid, _ in _mentions(reply, products, catalog)))[
        :MAX_HIGHLIGHT
    ]


def _mentions(
    reply: str, products: Sequence[Product | None], catalog: CatalogService
) -> list[tuple[str, int]]:
    """Each product named (`mentioned`) with its place in the reply, in reply order."""
    # normalize keeps dots for model numbers ("2.5"); a dot that ends a sentence goes.
    text = " " + re.sub(r"\.(?=\s|$)", " ", normalize(reply)) + " "
    ids = set(_ID.findall(reply.upper()))
    hits: list[tuple[int, str, str]] = []  # (position, id, matched name)
    short_names = {p.id: _short_names(p) for p in products if p is not None}
    called = Counter(name for names in short_names.values() for name in names)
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
        variants += [n for n in short_names[pid] if called[n] == 1]
        for variant in (v for v in dict.fromkeys(variants) if len(v) >= 4):
            if variant and (at := text.find(f" {variant} ")) >= 0:
                hits.append((at, pid, variant))
                break
        else:
            if pid in ids:
                hits.append((reply.upper().find(pid), pid, pid.lower()))
    names = [v for _, _, v in hits]
    kept = [h for h in hits if not any(h[2] != other and h[2] in other for other in names)]
    return [(pid, place) for place, pid, _ in sorted(kept)]
