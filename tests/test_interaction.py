"""InteractionDispatcher: the same verified events give the same page commands."""

from vagent.application.interaction import InteractionDispatcher, mentioned
from vagent.bootstrap import load_catalogs, load_sites
from vagent.domain.events import (
    CartViewed,
    PageRequested,
    PolicyViewed,
    ProductsFound,
    ProductViewed,
    SearchFilters,
)
from vagent.domain.page import OpenProduct, PageState, VisibleItem
from vagent.domain.ui_commands import (
    HighlightProducts,
    Navigate,
    OpenCart,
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

    assert visible == [HighlightProducts(product_ids=["NB-PH-001"], reason="referenced")]
    assert second == [
        HighlightProducts(product_ids=["NB-PH-001", "NB-PH-009"], reason="referenced")
    ]
    (preview,) = hidden
    assert isinstance(preview, ShowProductPreview) and preview.product_id == "NB-LP-002"
    assert (preview.price, preview.currency, preview.in_stock) == (4999, "SAR", True)


def test_nothing_moves_for_the_product_page_the_visitor_is_on() -> None:
    on_page = PageState(view="product", route="/p/x", product=OpenProduct(id="NB-PH-001"))
    d = dispatcher(on_page)

    assert d.on_events([ProductViewed(product_id="NB-PH-001")]) == []
    assert d.on_events([CartViewed(count=0)]) == [OpenCart()]


def test_a_policy_answer_opens_the_shops_page_for_it() -> None:
    assert dispatcher().on_events([PolicyViewed(topic="returns")]) == [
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

    assert commands == [
        HighlightProducts(product_ids=["NB-PH-002", "NB-PH-003"], reason="recommended")
    ]
    assert d.on_reply("Galaxy S22 Ultra again") == [
        HighlightProducts(product_ids=["NB-PH-002"], reason="recommended")
    ]


def test_names_inside_longer_names_and_products_not_on_screen_are_not_highlighted() -> None:
    d = dispatcher()

    # Pixel 8 Pro contains "Pixel 8"; the iPhone 15 (NB-PH-008) is not visible or found.
    assert d.on_reply("The Google Pixel 8 Pro is 3999 SAR; the iPhone 15 is not here.") == [
        HighlightProducts(product_ids=["NB-PH-005"], reason="recommended")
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

    assert d.commands[-1] == HighlightProducts(product_ids=["NB-PH-005"], reason="recommended")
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
    # The product opened counts as verified: the reply naming it may highlight it later.
    assert d.on_reply("Here is the Samsung Galaxy S23 Ultra.") == [
        HighlightProducts(product_ids=["NB-PH-001"], reason="recommended")
    ]
