"""Presentation modes: where the InteractionDispatcher presents each command.

ambient, compact and standard act on the host page; expanded presents inside the workspace
that covers it, and never frames, scrolls or navigates the hidden page on its own.
"""

import pytest
from pydantic import ValidationError

from vagent.application.interaction import InteractionDispatcher
from vagent.application.page_context import render_page
from vagent.bootstrap import load_catalogs, load_sites
from vagent.domain.events import (
    CartEdited,
    CartViewed,
    DocsSectionShown,
    OrderReviewRequested,
    PageRequested,
    PolicyViewed,
    ProductsFound,
    ProductViewed,
    QuickViewRequested,
    SearchFilters,
)
from vagent.domain.page import HostCapabilities, PageState
from vagent.domain.turns import UIAck
from vagent.domain.ui_commands import (
    MAX_CARDS,
    MAX_WORKSPACE_CARDS,
    CartUpdated,
    HighlightProducts,
    Navigate,
    OpenCart,
    OpenQuickView,
    ShowProductPreview,
    ShowProducts,
)

CATALOG = load_catalogs(load_sites())["demo-electronics"]
IDS = ["NB-PH-009", "NB-PH-001", "NB-PH-004", "NB-PH-005", "NB-PH-003", "NB-PH-002", "NB-PH-006"]
SEARCH = SearchFilters(category="smartphones")


def page(mode: str | None, **extra: object) -> PageState:
    return PageState.model_validate(
        {
            "view": "listing",
            "route": "/c/smartphones",
            "visible": [{"position": 1, "id": "NB-PH-009"}, {"position": 2, "id": "NB-PH-001"}],
            "capabilities": HostCapabilities(exact_ids=True).model_dump(),
            **({"presentation_mode": mode} if mode else {}),
            **extra,
        }
    )


def dispatcher(mode: str | None, live: bool = False, **extra: object) -> InteractionDispatcher:
    return InteractionDispatcher(
        catalog=CATALOG, currency="SAR", page=page(mode, **extra), live_cues=live
    )


def found(ids: list[str] = IDS) -> ProductsFound:
    return ProductsFound(search=SEARCH, product_ids=ids, total=len(ids))


def test_the_mode_defaults_to_standard_and_the_newer_name_wins() -> None:
    assert page(None).mode == "standard" and page(None).surface == "host"
    assert page(None, widget="compact").mode == "compact"
    both = page("expanded", widget="standard")
    assert both.mode == "expanded" and both.surface == "workspace"
    with pytest.raises(ValidationError):
        page("fullscreen")


@pytest.mark.parametrize("mode", ["ambient", "compact", "standard", None])
def test_host_modes_list_on_the_site_and_point_at_its_cards(mode: str | None) -> None:
    d = dispatcher(mode, live=True)
    listing, light = d.on_events([found()])

    assert isinstance(listing, ShowProducts) and listing.surface == "host"
    assert len(listing.cards) == MAX_CARDS  # standard's inline cards; the others hide them
    assert isinstance(light, HighlightProducts) and light.surface == "host"
    # A product on the page is pointed at where it is.
    (referenced,) = dispatcher(mode).on_events([ProductViewed(product_id="NB-PH-001")])
    assert isinstance(referenced, HighlightProducts) and referenced.surface == "host"
    assert isinstance(dispatcher(mode).on_events([CartViewed(count=1)])[0], OpenCart)


def test_expanded_presents_a_search_as_workspace_cards_in_result_order() -> None:
    d = dispatcher("expanded", live=True)
    listing, light = d.on_events([found()])

    assert isinstance(listing, ShowProducts) and listing.surface == "workspace"
    assert [c.product_id for c in listing.cards] == IDS[:MAX_WORKSPACE_CARDS]
    # Pointed at only among the cards the workspace shows, in the same order.
    assert isinstance(light, HighlightProducts) and light.surface == "workspace"
    assert light.product_ids == IDS[:MAX_WORKSPACE_CARDS]
    assert d.recommended == IDS[:MAX_WORKSPACE_CARDS]


def test_the_recommendation_order_is_the_same_in_every_mode() -> None:
    def named(mode: str) -> list[str]:
        d = dispatcher(mode)
        d.on_events([found(IDS[:4])])
        reply = f"{CATALOG.get('NB-PH-004').name.en} then {CATALOG.get('NB-PH-009').name.en}"
        d.on_reply(reply, final=True)
        return d.recommended

    assert named("expanded") == named("standard") == named("compact") == ["NB-PH-004", "NB-PH-009"]


def test_expanded_never_points_at_the_hidden_host_listing() -> None:
    # NB-PH-001 is on the host listing behind the workspace: the visitor cannot see it, so
    # it gets a workspace card rather than a host highlight or an exact host listing.
    d = dispatcher("expanded")
    (card,) = d.on_events([ProductViewed(product_id="NB-PH-001")])
    assert isinstance(card, ShowProductPreview) and card.surface == "workspace"
    # Asked about again: now its card is there and is pointed at.
    (again,) = d.on_events([ProductViewed(product_id="NB-PH-001")])
    assert isinstance(again, HighlightProducts) and again.surface == "workspace"
    assert again.product_ids == ["NB-PH-001"]


def test_cards_already_in_the_workspace_can_be_pointed_at_on_a_later_turn() -> None:
    d = dispatcher("expanded", workspace_cards=["NB-PH-005"])
    (light,) = d.on_events([ProductViewed(product_id="NB-PH-005")])
    assert isinstance(light, HighlightProducts) and light.surface == "workspace"


def test_a_reply_never_highlights_a_product_without_a_workspace_card() -> None:
    d = dispatcher("expanded")
    d.on_events([found(IDS[:2])])
    other = CATALOG.get("NB-PH-005").name.en  # on no card
    assert d.on_reply(f"Also consider {other}.") == []


def test_expanded_keeps_automatic_host_moves_off_the_hidden_page() -> None:
    d = dispatcher("expanded")
    assert d.on_events([PolicyViewed(topic="returns", show_page=True)]) == []
    assert d.on_events([DocsSectionShown(path="/help/returns", section="refunds")]) == []


def test_expanded_opens_quick_view_cart_and_checkout_inside_the_workspace() -> None:
    d = dispatcher("expanded")
    (quick,) = d.on_events([QuickViewRequested(action="open_quick_view", product_id="NB-PH-001")])
    assert isinstance(quick, OpenQuickView) and quick.surface == "workspace"
    (cart,) = d.on_events([CartViewed(count=1)])
    assert isinstance(cart, OpenCart) and cart.surface == "workspace"
    (go,) = d.on_events([OrderReviewRequested()])
    assert isinstance(go, Navigate) and (go.step, go.surface) == ("review", "workspace")
    # A cart edit is a notice, in every mode: it never opens the checkout.
    (notice,) = d.on_events([CartEdited(action="set_quantity", name="Phone", quantity=2)])
    assert isinstance(notice, CartUpdated)


def test_a_page_asked_for_by_name_still_opens_on_the_site() -> None:
    (go,) = dispatcher("expanded").on_events([PageRequested(page="category", category="laptops")])
    assert isinstance(go, Navigate) and go.surface == "host"
    (inside,) = dispatcher("expanded").on_events([PageRequested(page="cart")])
    assert isinstance(inside, Navigate) and inside.surface == "workspace"


def test_the_page_context_says_what_the_workspace_shows_and_what_it_hides() -> None:
    text = render_page(
        page("expanded", workspace_cards=["NB-PH-004"]), None, "lines_v1", max_items=8
    ).text
    assert "behind the workspace (not seen now)" in text
    assert "Cards the visitor sees in the workspace now, in order: NB-PH-004." in text
    assert "Widget mode: expanded — the workspace covers the website" in text
    standard = render_page(page("standard"), None, "lines_v1", max_items=8).text
    assert "visible products" in standard and "workspace" not in standard


def test_acks_may_echo_the_surface_and_reject_an_unknown_one() -> None:
    assert UIAck(seq=0, type="show_products", status="done", surface="workspace").surface
    with pytest.raises(ValidationError):
        UIAck.model_validate({"seq": 0, "type": "x", "status": "done", "surface": "modal"})
    with pytest.raises(ValidationError):
        page("expanded", workspace_cards=["bad id!"])
