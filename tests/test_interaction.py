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

    assert d.on_events([found]) == [
        ShowProducts(search=SEARCH, product_ids=["NB-PH-003", "NB-PH-002"], total=3)
    ]
    assert d.on_events([ProductsFound(search=SEARCH, product_ids=[], total=0)]) == []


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
