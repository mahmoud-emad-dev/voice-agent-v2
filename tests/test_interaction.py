"""InteractionDispatcher: the same verified events give the same page commands."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from vagent.application.interaction import InteractionDispatcher, mentioned, recommended_in
from vagent.application.services.catalog import CatalogService
from vagent.application.tools.price_words import price_words
from vagent.application.tools.shop import SearchProductsArgs, SearchProductsResult, search_products
from vagent.application.tools.spec import ToolContext
from vagent.bootstrap import load_catalogs, load_sites
from vagent.domain.catalog import Catalog, Localized, Product
from vagent.domain.events import (
    CartLineProposed,
    CartViewed,
    PageRequested,
    PolicyViewed,
    ProductsFound,
    ProductViewed,
    SearchFilters,
)
from vagent.domain.page import HostCapabilities, OpenProduct, PageState, VisibleItem
from vagent.domain.sessions import Session
from vagent.domain.ui_commands import (
    MAX_HIGHLIGHT,
    HighlightProducts,
    Navigate,
    OpenCart,
    ShowCartProposal,
    ShowProductPreview,
    ShowProducts,
)

CATALOG = load_catalogs(load_sites())["demo-electronics"]
PHONES = PageState(
    view="listing",
    route="/c/smartphones",
    visible=[
        VisibleItem(position=i + 1, id=pid)
        for i, pid in enumerate(["NB-PH-009", "NB-PH-001", "NB-PH-004", "NB-PH-005"])
    ],
)
SEARCH = SearchFilters(category="smartphones", brand="samsung", sort="price_asc")


def dispatcher(page: PageState | None = PHONES) -> InteractionDispatcher:
    return InteractionDispatcher(catalog=CATALOG, currency="SAR", page=page)


def highlight(*ids: str, reason: Literal["recommended", "referenced"]) -> HighlightProducts:
    return HighlightProducts(
        product_ids=list(ids),
        products=[CATALOG.product_cue(CATALOG.get(i)) for i in ids],
        reason=reason,
    )


def test_a_search_is_shown_with_its_filters_and_order() -> None:
    d = dispatcher()
    found = ProductsFound(search=SEARCH, product_ids=["NB-PH-003", "NB-PH-002"], total=3)

    (shown,) = d.on_events([found])
    assert isinstance(shown, ShowProducts)
    assert (shown.search, shown.product_ids, shown.total) == (SEARCH, ["NB-PH-003", "NB-PH-002"], 3)
    assert d.on_events([ProductsFound(search=SEARCH, product_ids=[], total=0)]) == []


def test_a_category_search_also_carries_the_shops_name_for_it() -> None:
    # The category is the shop's slug; hosts that key categories by name (KITRA: "Charger"
    # for "power-carry-charger") are given the name instead of refusing the slug.
    found = ProductsFound(search=SEARCH, product_ids=["NB-PH-003"], total=1)
    (shown,) = dispatcher().on_events([found])
    (any_kind,) = dispatcher().on_events(
        [ProductsFound(search=SearchFilters(query="phone"), product_ids=["NB-PH-003"], total=1)]
    )

    assert isinstance(shown, ShowProducts) and isinstance(any_kind, ShowProducts)
    assert (shown.search.category, shown.category_name) == ("smartphones", "Smartphones")
    assert any_kind.category_name is None


def test_a_search_brings_its_first_three_products_as_chat_cards() -> None:
    ids = ["NB-PH-003", "NB-PH-001", "NB-PH-002", "NB-PH-009"]
    english = PHONES.model_copy(update={"lang": "en"})
    found = ProductsFound(search=SEARCH, product_ids=ids, total=4)

    (shown,) = dispatcher(english).on_events([found])

    assert isinstance(shown, ShowProducts)
    assert [c.product_id for c in shown.cards] == ids[:3]  # result order, at most three
    on_sale, full_price, _ = shown.cards
    assert (on_sale.price, on_sale.regular_price, on_sale.currency) == (2248, 2499, "SAR")
    assert full_price.regular_price is None  # an old price only when really on sale
    assert full_price.name == "Samsung Galaxy S23 Ultra"


def test_cards_and_previews_are_named_in_the_visitors_language() -> None:
    found = ProductsFound(search=SEARCH, product_ids=["NB-SW-001"], total=1)
    arabic = PageState(view="listing", route="/", lang="ar")

    (shown,) = dispatcher(arabic).on_events([found])
    (preview,) = dispatcher(arabic).on_events([ProductViewed(product_id="NB-SW-002")])

    assert isinstance(shown, ShowProducts) and isinstance(preview, ShowProductPreview)
    assert shown.cards[0].name == "ساعة Samsung Galaxy Watch (46 مم)"
    assert (preview.name, preview.regular_price) == ("ساعة Apple Watch Series 7", 1599)


def test_a_product_lookup_highlights_it_if_visible_else_previews_it() -> None:
    d = dispatcher()

    visible = d.on_events([ProductViewed(product_id="NB-PH-001")])
    second = d.on_events([ProductViewed(product_id="NB-PH-009")])
    hidden = d.on_events([ProductViewed(product_id="NB-LP-002")])

    assert visible == [highlight("NB-PH-001", reason="referenced")]
    assert second == [highlight("NB-PH-001", "NB-PH-009", reason="referenced")]
    (preview,) = hidden
    assert isinstance(preview, ShowProductPreview) and preview.product_id == "NB-LP-002"
    assert (preview.price, preview.currency, preview.in_stock) == (4999, "SAR", True)


def test_nothing_moves_for_the_product_page_the_visitor_is_on() -> None:
    on_page = PageState(view="product", route="/p/x", product=OpenProduct(id="NB-PH-001"))
    d = dispatcher(on_page)

    assert d.on_events([ProductViewed(product_id="NB-PH-001")]) == []
    assert d.on_events([CartViewed(count=0)]) == [OpenCart()]


def test_a_policy_question_is_answered_where_the_visitor_is() -> None:
    assert dispatcher().on_events([PolicyViewed(topic="warranty")]) == []


def test_asked_to_see_the_policy_the_shops_page_opens() -> None:
    assert dispatcher().on_events([PolicyViewed(topic="returns", show_page=True)]) == [
        Navigate(page="policy", topic="returns")
    ]


def test_the_reply_highlights_the_products_it_names_in_order() -> None:
    d = dispatcher()
    d.on_events(
        [ProductsFound(search=SEARCH, product_ids=["NB-PH-003", "NB-PH-002", "NB-PH-001"], total=3)]
    )

    commands = d.on_reply(
        "أنصحك بـ Galaxy S22 Ultra بسعر 2902، أو Samsung Galaxy Z Flip3 5G الأرخص."
    )

    assert commands == [highlight("NB-PH-002", "NB-PH-003", reason="recommended")]
    assert d.on_reply("Galaxy S22 Ultra again") == [highlight("NB-PH-002", reason="recommended")]


def test_a_recommendation_beyond_the_listings_chat_cards_brings_its_own_cards() -> None:
    ids = ["NB-PH-003", "NB-PH-002", "NB-PH-001", "NB-PH-004", "NB-PH-005"]
    d = dispatcher(page=None)
    (listing,) = d.on_events([ProductsFound(search=SEARCH, product_ids=ids, total=5)])
    assert isinstance(listing, ShowProducts) and len(listing.cards) == 3  # the first three

    (command,) = d.on_reply("Take the Google Pixel 8 or the Galaxy S22 Ultra.", final=True)
    assert isinstance(command, HighlightProducts) and command.cards is not None
    assert [c.product_id for c in command.cards] == ["NB-PH-004", "NB-PH-002"]
    # Named products the cards already show: no cards of its own.
    (on_strip,) = d.on_reply("The Galaxy S22 Ultra is the one.", final=True)
    assert isinstance(on_strip, HighlightProducts) and on_strip.cards is None


def test_a_reply_naming_no_product_lights_the_search_results_in_order() -> None:
    ids = [p.id for p in CATALOG.catalog.products][:MAX_HIGHLIGHT]
    d = dispatcher()
    d.on_events([ProductsFound(search=SEARCH, product_ids=ids, total=40)])

    assert d.on_reply("Here are a few") == []  # a streamed prefix does not fall back
    (command,) = d.on_reply("Here are a few good options.", final=True)

    # The whole listing (search limit = MAX_HIGHLIGHT = 10), in the search's own order.
    assert command == highlight(*ids, reason="recommended")
    assert MAX_HIGHLIGHT == 10


def test_no_result_order_fallback_without_a_search_or_after_a_referenced_highlight() -> None:
    assert dispatcher().on_reply("Our return window is 14 days.", final=True) == []
    d = dispatcher()
    d.on_events([ProductsFound(search=SEARCH, product_ids=["NB-PH-003", "NB-PH-002"], total=2)])
    d.on_events([ProductViewed(product_id="NB-PH-002")])
    assert d.on_reply("That one is in stock.", final=True) == []
    browse = dispatcher()
    browse.on_events(
        [ProductsFound(search=SEARCH, product_ids=["NB-PH-003"], total=1, browse=True)]
    )
    assert browse.on_reply("Here is the category.", final=True) == []


def test_names_inside_longer_names_and_products_not_on_screen_are_not_highlighted() -> None:
    d = dispatcher()

    # Pixel 8 Pro contains "Pixel 8"; the iPhone 15 (NB-PH-008) is not visible or found.
    assert d.on_reply("The Google Pixel 8 Pro is 3999 SAR; the iPhone 15 is not here.") == [
        highlight("NB-PH-005", reason="recommended")
    ]
    assert d.on_reply("Nothing to show.") == []


def test_ids_count_as_mentions() -> None:
    products = [CATALOG.find("NB-PH-004"), CATALOG.find("NB-PH-009")]
    assert mentioned("NB-PH-009 is the one", products, CATALOG) == ["NB-PH-009"]


def test_a_name_that_ends_a_sentence_still_counts() -> None:
    products = [CATALOG.find("NB-PH-002"), CATALOG.find("NB-PH-003")]
    reply = "Two picks: Galaxy S22 Ultra and Samsung Galaxy Z Flip3 5G."
    assert mentioned(reply, products, CATALOG) == ["NB-PH-002", "NB-PH-003"]


def test_a_name_without_its_bracketed_note_counts() -> None:
    products = [CATALOG.find("NB-EB-001"), CATALOG.find("NB-EB-013")]
    reply = (
        "AirPods Pro (2nd generation) for 949, or Amazon Basics Earphones with Lightning Connector."
    )
    assert mentioned(reply, products, CATALOG) == ["NB-EB-001", "NB-EB-013"]


def test_an_arabic_name_counts_and_sources_are_kept() -> None:
    d = dispatcher()
    d.on_events([ProductViewed(product_id="NB-PH-001")])

    d.on_reply("أنصحك بـ جوال Google Pixel 8 Pro")

    assert d.commands[-1] == highlight("NB-PH-005", reason="recommended")
    assert d.sources == ["event", "reply_names"]


def test_a_page_the_visitor_asked_for_is_shown() -> None:
    d = dispatcher()

    commands = d.on_events(
        [
            PageRequested(page="product", product_id="NB-PH-001", options={"storage": "512"}),
            PageRequested(page="category", category="laptops"),
        ]
    )

    assert commands == [
        Navigate(page="product", product_id="NB-PH-001", options={"storage": "512"}),
        Navigate(page="category", category="laptops"),
    ]
    # Category navigation is browse-only even if the answer mentions a verified product.
    assert d.on_reply("Here is the Samsung Galaxy S23 Ultra.") == []
    assert d.on_events([ProductViewed(product_id="NB-PH-001")]) == []


@pytest.fixture(scope="module")
def kitra() -> CatalogService:
    fixture = Path(__file__).resolve().parents[2] / "catalog-snapshot/catalog.json"
    if not fixture.is_file():
        pytest.skip("no catalog snapshot")
    return CatalogService(Catalog.model_validate_json(fixture.read_text()))


@pytest.mark.anyio
@pytest.mark.parametrize(
    "query", [None, "smart-phones", "smartphones", "smartphnoes", "جوالات", "الجوالات"]
)
async def test_category_only_search_filters_without_cues(
    kitra: CatalogService, query: str | None
) -> None:
    ctx = ToolContext(
        "kitra",
        Session(
            session_id="s" * 16, tenant_id="test", site_id="kitra", created_at=datetime.now(UTC)
        ),
        "en",
        catalog=kitra,
    )
    output = await search_products(
        SearchProductsArgs(query=query, category=None if query else "phones-smartphone"), ctx
    )
    assert isinstance(output.result, SearchProductsResult)
    assert output.result.applied["category"] == "phones-smartphone"
    assert "query" not in output.result.applied and output.result.products
    d = InteractionDispatcher(kitra, "SAR", None, live_cues=True)
    show, cues = d.on_events(output.events)
    assert isinstance(show, ShowProducts) and show.search.query is None
    assert show.browse and not show.products and not show.cards
    # Voice: the browse's products as name cues only: what the voice
    # names of the listing lights; never the first ones when it names none.
    assert isinstance(cues, HighlightProducts) and cues.paced is False
    assert cues.product_ids == [p.id for p in output.result.products][: len(cues.product_ids)]
    assert d.recommended == []
    # Text: a reply that names a product of the browse points at it; one naming none, nothing.
    text = InteractionDispatcher(kitra, "SAR", None)
    text.on_events(output.events)
    assert text.on_reply("Here are our phones.", final=True) == []
    first = output.result.products[0]
    (named,) = text.on_reply(f"Try the {first.name}.", final=True)
    assert isinstance(named, HighlightProducts) and named.product_ids == [first.id]


@pytest.mark.anyio
async def test_live_search_sends_verified_cues_at_tool_finish(kitra: CatalogService) -> None:
    ctx = ToolContext(
        "kitra",
        Session(
            session_id="s" * 16, tenant_id="test", site_id="kitra", created_at=datetime.now(UTC)
        ),
        "en",
        catalog=kitra,
    )
    output = await search_products(SearchProductsArgs(query="iPhone 17e"), ctx)
    d = InteractionDispatcher(kitra, "SAR", None, live_cues=True)
    show, cues = d.on_events(output.events)
    assert isinstance(show, ShowProducts) and isinstance(cues, HighlightProducts)
    assert show.search.query == "iPhone 17e" and not show.browse
    assert [p.product_id for p in show.products] == show.product_ids
    assert cues.products == show.products[:MAX_HIGHLIGHT]
    assert cues.product_ids == show.product_ids[:MAX_HIGHLIGHT]
    apple = cues.products[0]
    assert apple.brand == "Apple" and "iPhone 17e" in apple.model
    assert apple.name == kitra.get(apple.product_id).name.en
    assert apple.name_ar == (kitra.get(apple.product_id).name.ar or None)
    assert d.on_reply(apple.name) == []

    ungrounded = await search_products(SearchProductsArgs(query="iPhone 17e fictitious"), ctx)
    (event,) = ungrounded.events
    assert isinstance(event, ProductsFound) and event.product_ids
    assert event.search.query is None and not event.browse


def _kitra_ctx(kitra: CatalogService) -> ToolContext:
    session = Session(
        session_id="s" * 16, tenant_id="test", site_id="kitra", created_at=datetime.now(UTC)
    )
    return ToolContext("kitra", session, "en", catalog=kitra)


@pytest.mark.anyio
@pytest.mark.parametrize("brand", ["sony", "SONY", " Sony ", "سوني"])
async def test_a_brand_reaches_the_page_as_the_shops_slug_and_name(
    kitra: CatalogService, brand: str
) -> None:
    # Brand=sony and type Camera listed 0 on KITRA, whose filter wants "Sony"
    # (5 cameras). However the brand was said, the page gets the slug and the shop's name.
    args = SearchProductsArgs(category="creator-camera", brand=brand)
    output = await search_products(args, _kitra_ctx(kitra))
    assert isinstance(output.result, SearchProductsResult) and output.result.total == 5
    (show, *_) = InteractionDispatcher(kitra, "SAR", None).on_events(output.events)
    assert isinstance(show, ShowProducts) and len(show.product_ids) == 5
    assert (show.search.brand, show.brand_name) == ("sony", "Sony")
    assert (show.search.category, show.category_name) == ("creator-camera", "Camera")


@pytest.mark.anyio
async def test_an_unknown_brand_is_reported_and_never_filters_the_page(
    kitra: CatalogService,
) -> None:
    output = await search_products(SearchProductsArgs(brand="Sonny Corp"), _kitra_ctx(kitra))
    assert isinstance(output.result, SearchProductsResult)
    assert output.result.not_found == ["Sonny Corp"] and not output.events


def test_cue_facts_carry_the_vocabularys_spellings(kitra: CatalogService) -> None:
    # A voice says "آيفون 18 برو" or "الجالكسي S26 الترا", not the shop's English title.
    iphone = kitra.product_cue(kitra.get("KT-001"))
    assert iphone.aliases == ("ايفون 18 Pro", "ايفون")  # "آيفون" is the same word to the matcher
    assert iphone.brand_aliases == ("ابل", "آبل")
    galaxy = kitra.product_cue(kitra.get("KT-008"))
    assert "جالكسي S26 Ultra" in galaxy.aliases and "سامسونج" in galaxy.brand_aliases
    fuji = kitra.product_cue(kitra.get("KT-158"))
    assert fuji.aliases == () and fuji.brand_aliases == ("فوجي فيلم", "فوجي")


def test_reading_a_products_facts_does_not_move_the_page() -> None:
    """ "does this phone support wireless charging?" is answered where the
    visitor is; a product already on the page is still pointed at."""
    page = PageState(
        view="listing",
        route="#shop?brand=Apple",
        visible=[VisibleItem(position=1, id="NB-PH-001")],
        widget="compact",
        capabilities=HostCapabilities(exact_ids=True),
    )
    assert dispatcher(page).on_events([ProductViewed(product_id="NB-LP-002")]) == []
    (only,) = dispatcher(page).on_events([ProductViewed(product_id="NB-PH-001")])
    assert isinstance(only, HighlightProducts)


def test_a_reply_recommending_a_product_it_looked_up_is_the_recommendation() -> None:
    """Looked up (pointed at as referenced) and then recommended alone: the agent's list is
    that one product, not the search's first three ("the second" is then unclear, asked)."""
    d = dispatcher()
    ids = ["NB-PH-003", "NB-PH-002", "NB-PH-001"]
    d.on_events([ProductsFound(search=SEARCH, product_ids=ids, total=3)])
    d.on_events([ProductViewed(product_id="NB-PH-002")])
    d.on_reply(f"I recommend the {CATALOG.get('NB-PH-002').name.en}.", final=True)
    assert d.recommended == ["NB-PH-002"]


def test_a_review_while_the_checkout_is_open_refreshes_it_and_never_reopens() -> None:
    from vagent.domain.events import CartEdited, OrderReviewRequested
    from vagent.domain.page import CheckoutState
    from vagent.domain.ui_commands import CartUpdated, CheckoutUpdated, Navigate

    closed = PageState(view="product", route="/p/x")
    open_ = closed.model_copy(update={"checkout": CheckoutState(open=True, step="shipping")})
    placed = closed.model_copy(update={"checkout": CheckoutState(open=True, step="placed")})
    review = [OrderReviewRequested()]
    assert isinstance(InteractionDispatcher(CATALOG, "SAR", closed).on_events(review)[0], Navigate)
    (refresh,) = InteractionDispatcher(CATALOG, "SAR", open_).on_events(review)
    assert refresh == CheckoutUpdated(step="review")
    # A finished order: a new review is a new checkout.
    assert isinstance(InteractionDispatcher(CATALOG, "SAR", placed).on_events(review)[0], Navigate)
    # A cart change while it is open: the notice, and the open checkout re-reads the order.
    coupon = [CartEdited(action="apply_coupon", name="SAVE10", quantity=0)]
    notice, update = InteractionDispatcher(CATALOG, "SAR", open_).on_events(coupon)
    assert isinstance(notice, CartUpdated) and update == CheckoutUpdated(changed=["coupon"])
    assert len(InteractionDispatcher(CATALOG, "SAR", closed).on_events(coupon)) == 1


def test_products_named_from_a_category_browse_are_pointed_at() -> None:
    # A bare browse, then the reply named products: nothing to light.
    browse = ProductsFound(
        search=SearchFilters(category="smartphones"),
        product_ids=["NB-PH-001", "NB-PH-002"],
        total=2,
        browse=True,
    )
    d = dispatcher()
    assert d.on_events([browse]) == []  # it waits for the reply
    shown, named = d.on_reply("The Samsung Galaxy S23 Ultra is a good pick.", final=True)
    assert isinstance(shown, ShowProducts) and shown.browse and not shown.cards
    assert isinstance(named, HighlightProducts) and named.product_ids == ["NB-PH-001"]
    assert named.cards and named.cards[0].product_id == "NB-PH-001"  # its card in the chat
    quiet = dispatcher()
    quiet.on_events([browse])
    (only,) = quiet.on_reply("Here are our phones.", final=True)
    assert only.type == "show_products"


def named_search(query: str = "Galaxy S23 Ultra", **filters: object) -> ProductsFound:
    ids = ["NB-PH-001", "NB-PH-002"]
    return ProductsFound(
        search=SearchFilters(query=query, **filters),
        product_ids=ids,
        total=2,
        products=[CATALOG.product_cue(CATALOG.get(i)) for i in ids],
        by_query=True,
    )


def test_a_model_looked_up_to_be_offered_leaves_the_shops_page_where_it_is() -> None:
    d = dispatcher()
    offer = CartLineProposed(
        proposal_id="p1",
        product_id="NB-PH-001",
        sku="NB-PH-001",
        options={},
        quantity=1,
        unit_price=4999,
    )
    assert d.on_events([named_search()]) == []  # what the turn does with it comes first
    (card,) = d.on_events([offer])
    assert isinstance(card, ShowCartProposal)
    assert not any(isinstance(c, ShowProducts) for c in d.on_reply("Confirm it?", final=True))


def test_a_model_the_reply_talks_about_is_still_shown() -> None:
    d = dispatcher()
    d.on_events([named_search()])
    shown = d.on_reply("The Galaxy")  # the reply begins: its listing goes out, once
    assert [c.type for c in shown] == ["show_products"]
    assert not any(isinstance(c, ShowProducts) for c in d.on_reply("The Galaxy S23", final=True))


def test_a_search_over_a_range_is_shown_at_once() -> None:
    for search in (named_search(max_price=5000), named_search("camera phone")):
        assert [c.type for c in dispatcher().on_events([search])] == ["show_products"]


def test_products_of_an_earlier_search_are_pointed_at_after_a_later_browse() -> None:
    # Two searches in one turn, the last a bare category; the reply named the first's.
    d = dispatcher()
    for pid in ("NB-PH-001", "NB-PH-003"):
        found = ProductsFound(search=SEARCH, product_ids=[pid], total=1, browse=True)
        d.on_events([found])
    (lit,) = d.on_reply(f"I suggest the {CATALOG.get('NB-PH-001').name.en}.", final=True)
    assert isinstance(lit, HighlightProducts) and lit.product_ids == ["NB-PH-001"]
    assert [c.product_id for c in lit.cards or []] == ["NB-PH-001"]  # not on that page: its card


def test_a_reply_names_products_without_their_size_or_whom_they_are_for() -> None:
    # "زيفار رجالى 100 مل" was not found in "زيفار رجالي", so of two recommended
    # products one was remembered and "compare the two" had no pair.
    def perfume(pid: str, en: str, ar: str) -> Product:
        phone = CATALOG.get("NB-PH-001")
        return phone.model_copy(update={"id": pid, "name": Localized(en=en, ar=ar)})

    zifar = perfume("P-1", "Zifar men's 100 ml", "زيفار  رجالى 100 مل")
    nordal = perfume("P-2", "Nordal for men", "نوردال رجالى")
    rimal = perfume("P-3", "Al Rimal 100 ml", "عطر الرمال 100 مل")
    lumo_his = perfume("P-4", "Lumo for men 100 ml", "لومو رجالي 100 مل")
    lumo_hers = perfume("P-5", "Lumo for women 100 ml", "لومو نسائي 100 مل")
    shelf = [zifar, nordal, rimal, lumo_his, lumo_hers]

    def named(reply: str) -> list[str]:
        return mentioned(reply, shelf, CATALOG)

    assert named('الأول "زيفار رجالي" بسعر 120 ريال، والثاني "نوردال رجالي".') == ["P-1", "P-2"]
    assert named("عطر الرمال بسعر 210 ريال، وعندك زيفار الرجالي") == ["P-3", "P-1"]
    assert named("لومو نسائي أنعم") == ["P-5"]
    assert named("خط لومو فيه أكثر من عطر") == []  # two are called that: neither is meant


def test_in_voice_a_looked_up_model_waits_only_when_the_first_sound_is_reported() -> None:
    def voice(reported: bool) -> InteractionDispatcher:
        return InteractionDispatcher(
            catalog=CATALOG, currency="SAR", page=PHONES, live_cues=True, speech_reported=reported
        )

    at_once = voice(False)
    assert at_once.on_events([named_search()])[0].type == "show_products"
    assert at_once.on_speech() == []

    waits = voice(True)
    assert waits.on_events([named_search()]) == []
    assert [c.type for c in waits.on_speech()] == ["show_products", "highlight_products"]
    assert waits.on_speech() == []  # once


def whole_category() -> ProductsFound:
    return ProductsFound(
        search=SearchFilters(category="smartphones"),
        product_ids=["NB-PH-001", "NB-PH-002"],
        total=8,
        browse=True,
    )


@pytest.mark.parametrize(
    ("asked", "reply", "opens"),
    [
        # It asks first, then gives an example: the visitor has not chosen anything yet.
        (
            "تقصد أي جوال؟",
            "أبشر، وش الميزانية اللي في بالك؟ مثلاً عندنا Samsung Galaxy S23 Ultra.",
            False,
        ),
        ("I want a phone", "Sure! What is your budget?", False),
        ("a phone for photos", "The Samsung Galaxy S23 Ultra is the best. Shall I add it?", True),
        ("do you sell phones?", "Yes, eight of them are in stock.", True),
        ("وريني الجوالات", "تفضل. وش ميزانيتك؟", True),  # asked to be shown
        ("show me phones", "Here they are. What is your budget?", True),
    ],
)
@pytest.mark.parametrize("live", [False, True])
def test_a_whole_category_opens_only_when_the_reply_does_not_ask_first(
    asked: str, reply: str, opens: bool, live: bool
) -> None:
    d = InteractionDispatcher(
        catalog=CATALOG,
        currency="SAR",
        page=PHONES,
        live_cues=live,
        speech_reported=live,
        asked=asked,
    )
    say = d.on_speech if live else d.on_reply
    say("تبي جوال؟ لحظة. ")  # said before the search: not what decides
    assert d.on_events([whole_category()]) == []
    said = "تبي جوال؟ لحظة. "
    for word in reply.split():
        said += word + " "
        say(said)
    say(said, final=True)
    assert ("show_products" in [c.type for c in d.commands]) is opens


@pytest.mark.parametrize(
    ("reply", "shows"), [("هل تفضلها رجالية أم نسائية؟", 0), ("هذه مختاراتنا.", 2)]
)
def test_looking_around_without_a_need_shows_nothing_while_the_reply_asks(
    reply: str, shows: int
) -> None:
    """A search with nothing in it, one product read, then a question."""
    d = dispatcher(page=None)
    found = ProductsFound(search=SearchFilters(), product_ids=["NB-PH-001"], total=1)
    assert d.on_events([found, ProductViewed(product_id="NB-LP-002")]) == []
    d.on_reply(reply, final=True)
    kinds = [c.type for c in d.commands if c.type != "highlight_products"]
    assert kinds == ["show_products", "show_product_preview"][:shows]


def test_a_category_narrowed_by_anything_opens_at_once() -> None:
    for search in (SEARCH, SearchFilters(category="smartphones", max_price=2000)):
        found = ProductsFound(search=search, product_ids=["NB-PH-001"], total=1)
        assert [c.type for c in dispatcher().on_events([found])] == ["show_products"]


FOUND = ["NB-PH-001", "NB-PH-002", "NB-PH-003"]


def found_for(purpose: Literal["inform", "recommend", "show"]) -> ProductsFound:
    return ProductsFound(search=SEARCH, product_ids=FOUND, total=3, by_query=True, purpose=purpose)


def test_a_search_made_only_to_know_never_moves_the_page_even_when_its_product_is_named() -> None:
    d = dispatcher(page=None)
    assert d.on_events([found_for("inform")]) == []
    d.on_reply(f"The cheapest is the {CATALOG.get('NB-PH-002').name.en}.", final=True)
    assert d.commands == []
    assert d.recommended[0] == "NB-PH-001"  # "the first one" still means something


@pytest.mark.parametrize("live", [False, True])
def test_the_page_lists_what_the_reply_recommends_in_its_order_and_nothing_else(live: bool) -> None:
    d = InteractionDispatcher(CATALOG, "SAR", None, live_cues=live, speech_reported=live)
    third, first = CATALOG.get("NB-PH-003").name.en, CATALOG.get("NB-PH-001").name.en
    assert d.on_events([found_for("recommend"), ProductViewed(product_id="NB-PH-003")]) == []
    say = d.on_speech if live else d.on_reply
    assert say(f"I would take the {third}") == []  # one so far: more may follow
    say(f"I would take the {third}, or the {first}.")
    say(f"I would take the {third}, or the {first}. Which one?", final=True)
    shown = [c for c in d.commands if isinstance(c, ShowProducts)]
    assert [c.product_ids for c in shown] == [["NB-PH-003", "NB-PH-001"]]
    assert shown[0].match_policy == "exact_ids" and d.recommended == ["NB-PH-003", "NB-PH-001"]


def test_one_recommendation_shows_as_soon_as_the_reply_is_all_said() -> None:
    d = InteractionDispatcher(CATALOG, "SAR", None, live_cues=True, speech_reported=True)
    d.on_events([found_for("recommend")])
    said = f"Take the {CATALOG.get('NB-PH-002').name.en}."
    (show, cue) = d.on_speech(said, done=True)
    assert isinstance(show, ShowProducts) and show.product_ids == ["NB-PH-002"]
    assert isinstance(cue, HighlightProducts)
    assert d.on_speech(said, final=True) == []  # not twice


@pytest.mark.parametrize(
    ("reply", "shown"), [("For photos or for games?", []), ("Here is what I would pick.", FOUND)]
)
def test_a_recommendation_that_names_none_shows_the_search_unless_it_asks(
    reply: str, shown: list[str]
) -> None:
    d = dispatcher(page=None)
    d.on_events([found_for("recommend")])
    d.on_reply(reply, final=True)
    assert [i for c in d.commands if isinstance(c, ShowProducts) for i in c.product_ids] == shown


def test_a_recommendation_from_two_searches_lists_both() -> None:
    d = dispatcher(page=None)
    laptop = found_for("recommend").model_copy(update={"product_ids": ["NB-LP-002"], "total": 1})
    d.on_events([found_for("recommend")])
    d.on_events([laptop])
    names = [CATALOG.get(i).name.en for i in ("NB-PH-001", "NB-LP-002")]
    d.on_reply(f"The {names[0]} and the {names[1]}.", final=True)
    (show,) = [c for c in d.commands if isinstance(c, ShowProducts)]
    assert show.product_ids == ["NB-PH-001", "NB-LP-002"]


def test_a_model_spelled_the_voices_way_is_known_by_its_price() -> None:
    d = InteractionDispatcher(CATALOG, "SAR", None, live_cues=True, speech_reported=True)
    d.on_events([found_for("recommend")])
    a, b = CATALOG.get("NB-PH-003"), CATALOG.get("NB-PH-001")
    d.on_speech(
        f"عندك فليب ثلاثة بـ{a.price:,.0f} ريال، أو إس بسعر {price_words(b.price, 'ar')} ريال؟",
        True,
    )
    (show,) = [c for c in d.commands if isinstance(c, ShowProducts)]
    assert show.product_ids == [a.id, b.id]


def test_a_product_known_by_its_price_keeps_its_place_before_one_known_by_name() -> None:
    d = InteractionDispatcher(CATALOG, "SAR", None, live_cues=True, speech_reported=True)
    d.on_events([found_for("recommend")])
    a, b = CATALOG.get("NB-PH-003"), CATALOG.get("NB-PH-001")
    d.on_speech(f"عندك فليب ثلاثة بـ{a.price:g} ريال، والثاني {b.name.en}")  # its price follows
    (show,) = [c for c in d.commands if isinstance(c, ShowProducts)]
    assert show.product_ids == [a.id, b.id]


@pytest.mark.parametrize("hundred", ["مية", "مئة", "مائة"])
def test_a_price_is_known_as_live_transcripts_spell_it(hundred: str) -> None:
    d = dispatcher(page=None)
    phone = CATALOG.get("NB-PH-003")
    d.on_events([found_for("recommend")])
    words = price_words(phone.price, "ar").replace("ث", "ت").replace("مية", hundred)
    d.on_reply(f"أرشح لك فليب ثلاثة ب{words} ريال.", final=True)
    (show,) = [c for c in d.commands if isinstance(c, ShowProducts)]
    assert "ث" in price_words(phone.price, "ar") and show.product_ids == [phone.id]


def test_the_visitors_own_budget_names_no_product() -> None:
    d = dispatcher(page=None)
    price = CATALOG.get("NB-PH-001").price
    d.asked = f"a phone up to {price:g}"
    d.on_events([found_for("recommend")])
    d.on_reply(f"Under {price:g}, is it for photos or for games?", final=True)
    assert d.commands == []


@pytest.mark.parametrize("live", [False, True])
def test_where_the_page_cannot_list_given_products_the_cards_are_still_the_ones_named(
    live: bool,
) -> None:
    """The reply named two and the cards showed the search's
    first three, one of them sold out; "the first one" was then the cards' first."""
    page = PageState(view="listing", route="/", capabilities=HostCapabilities(exact_ids=False))
    d = InteractionDispatcher(CATALOG, "SAR", page, live_cues=live, speech_reported=live)
    laptops = found_for("recommend").model_copy(
        update={"product_ids": ["NB-LP-001", "NB-LP-002"], "total": 2}
    )
    assert d.on_events([found_for("recommend")]) == d.on_events([laptops]) == []
    third, second, laptop = (CATALOG.get(i) for i in ("NB-PH-003", "NB-PH-002", "NB-LP-002"))
    said = f"Take the {third.name.en}, or the one for {second.price:g} SAR"
    say = d.on_speech if live else d.on_reply
    say(said + ".")
    say(f"{said}, or the {laptop.name.en}.", final=True)

    (show,) = [c for c in d.commands if isinstance(c, ShowProducts)]  # the page moves once
    # The phones' own listing, the named ones first so the site brings them onto its page.
    assert show.product_ids == [third.id, second.id, FOUND[0]] and show.match_policy == "filter"
    assert [c.product_id for c in show.cards] == [third.id, second.id]
    last = [c for c in d.commands if isinstance(c, HighlightProducts)][-1]
    named = [third.id, second.id, laptop.id]
    assert last.product_ids == d.recommended == named
    assert [c.product_id for c in last.cards or []] == named


def test_of_two_products_at_one_price_the_one_whose_brand_is_said_is_meant() -> None:
    a, b = CATALOG.get("NB-PH-001"), CATALOG.get("NB-CH-005")
    b = b.model_copy(update={"price": a.price})
    assert a.brand != b.brand
    one, two = CATALOG.product_cue(a).brand, CATALOG.product_cue(b).brand
    price = f"{a.price:g} SAR"

    def meant(reply: str) -> list[str]:
        return recommended_in(reply, [a, b], CATALOG, "")

    assert meant(f"The {two} one is {price}.") == [b.id]
    assert meant(f"The {two} one is {price}, and the {one} one is {price} too.") == [b.id, a.id]
    assert meant(f"It is {price}.") == []


def test_a_section_opened_for_a_named_product_brings_that_product_onto_the_page() -> None:
    """A search by category alone opened the gift section with no
    product ids, and the set the reply named was not on its first page."""
    page = PageState(view="listing", route="/", capabilities=HostCapabilities(exact_ids=False))
    third, laptop = CATALOG.get("NB-PH-003"), CATALOG.get("NB-LP-002")
    d = dispatcher(page=page)
    section = SearchFilters(category="phones")
    found = ProductsFound(
        search=section, product_ids=FOUND, total=9, browse=True, purpose="recommend"
    )
    assert d.on_events([found]) == []
    d.on_reply(f"Take the {third.name.en}.", final=True)
    (show,) = [c for c in d.commands if isinstance(c, ShowProducts)]
    assert show.search == section and not show.browse
    assert show.product_ids == [third.id, *FOUND[:2]]

    # Named after only reading its details: its own section, not the one searched before.
    d = dispatcher(page=page)
    d.on_events([found, ProductViewed(product_id=laptop.id)])
    d.on_reply(f"Better, the {laptop.name.en}.", final=True)
    (show,) = [c for c in d.commands if isinstance(c, ShowProducts)]
    assert show.search.category == laptop.category and show.product_ids == [laptop.id]
