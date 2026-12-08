"""What the model gets to resolve "the first two", "the second one" and "this one" against,
and which page it is: the newest the visitor showed, never a late or replayed one.

The model resolves references from the rendered page (positions -> ids); these tests pin
that the positions it reads are the visitor's screen order after filtering, sorting and
"show more", and that the page it reads follows the visitor during a conversation.
"""

import re

import pytest

from tests.test_catalog import service
from tests.test_turn_service import make_service
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.interaction import InteractionDispatcher
from vagent.application.page_context import render_page
from vagent.domain.events import PageRequested, ProductViewed
from vagent.domain.page import PageState, is_stale
from vagent.domain.turns import TurnRequest
from vagent.domain.ui_commands import HighlightProducts, Navigate
from vagent.observability.measurement import TurnRecord

SITE = "demo-electronics"
BY_PRICE = ["NB-PH-006", "NB-PH-003", "NB-PH-004", "NB-PH-007", "NB-PH-002", "NB-PH-008"]


def listing(ids: list[str], rev: int | None = None, **fields: object) -> PageState:
    return PageState.model_validate(
        {
            "view": "listing",
            "route": "/shop?type=smartphones",
            "category": "smartphones",
            "visible": [{"position": i + 1, "id": pid} for i, pid in enumerate(ids)],
            "rev": rev,
        }
        | fields
    )


def at(text: str, *positions: int) -> list[str]:
    """The ids a reader of the page context finds at these screen positions."""
    found = dict(re.findall(r"^(\d+)\. (\S+)", text, re.MULTILINE))
    return [found[str(p)] for p in positions]


def test_the_first_two_and_the_second_follow_the_sorted_filtered_screen_order() -> None:
    page = listing(
        BY_PRICE,
        sort="price_asc",
        filters={"brand": ["Samsung", "Google"], "max_price": 4000},
        total=6,
    )
    text = render_page(page, service(), "lines_v1", max_items=8).text

    assert "sort price_asc" in text and "max_price=4000" in text and "6 results" in text
    assert at(text, 1, 2) == ["NB-PH-006", "NB-PH-003"]  # "compare the first two"
    assert at(text, 2) == ["NB-PH-003"]  # "open the second product"
    # Sorted the other way, the same words point at other products.
    flipped = render_page(listing(BY_PRICE[::-1], sort="price_desc"), service(), "lines_v1", 8)
    assert at(flipped.text, 1, 2) == ["NB-PH-008", "NB-PH-002"]


def test_after_show_more_positions_continue_and_the_rest_is_counted() -> None:
    # Two "pages" of a listing drawn one under the other: positions run on, the context
    # lists the first max_items and says how many more are shown.
    shown = [p.id for p in service().catalog.products[:24]]
    page = render_page(listing(shown, total=40), service(), "lines_v1", max_items=8)

    assert at(page.text, 1, 8) == [shown[0], shown[7]]
    assert "(+16 more below)" in page.text and "40 results" in page.text


def test_this_on_a_product_page_is_the_open_product_not_a_card_beside_it() -> None:
    # A store's product page also draws related cards; "the second one" must not land there.
    page = PageState.model_validate(
        {
            "view": "product",
            "route": "p/NB-PH-001",
            "visible": [{"position": 1, "id": "NB-PH-001"}, {"position": 2, "id": "NB-PH-006"}],
            "product": {"id": "NB-PH-001", "selected": {"storage": "256"}},
        }
    )
    text = render_page(page, service(), "lines_v1", max_items=8).text

    assert "product page open: NB-PH-001" in text and "selected storage=256" in text
    assert "NB-PH-006" not in text and "visible products" not in text


def test_opening_the_second_product_frames_it_or_navigates_to_it() -> None:
    page = listing(BY_PRICE)
    d = InteractionDispatcher(catalog=service(), currency="SAR", page=page)

    # Looked up: the card is on screen, so it is framed, not previewed elsewhere.
    (cue,) = d.on_events([ProductViewed(product_id="NB-PH-003")])
    assert isinstance(cue, HighlightProducts)
    assert cue.product_ids == ["NB-PH-003"] and cue.reason == "referenced"
    # Asked to open it: the store's own product page.
    (nav,) = d.on_events([PageRequested(page="product", product_id="NB-PH-003")])
    assert isinstance(nav, Navigate) and nav.product_id == "NB-PH-003"


def test_a_page_is_stale_only_when_both_carry_a_revision_and_it_is_older() -> None:
    old, new = listing(BY_PRICE, rev=100), listing(BY_PRICE, rev=200)
    assert is_stale(old, new) and not is_stale(new, old) and not is_stale(new, new)
    assert not is_stale(old, None) and not is_stale(listing(BY_PRICE), new)  # unrevised: kept


@pytest.mark.anyio
async def test_the_page_changing_mid_conversation_moves_the_references_with_it() -> None:
    model, records = FakeTextModel(), list[TurnRecord]()
    turns = make_service(model, records)

    first = await turns.handle(
        TurnRequest(site_id=SITE, message="the second one?", page=listing(BY_PRICE, rev=100))
    )
    resorted = listing(BY_PRICE[::-1], rev=200, sort="price_desc")
    await turns.handle(
        TurnRequest(
            site_id=SITE, session_id=first.session_id, message="and the second?", page=resorted
        )
    )

    sent = [call[1][-1].content for call in model.calls]
    assert at(sent[0], 2) == ["NB-PH-003"] and at(sent[1], 2) == ["NB-PH-002"]


@pytest.mark.anyio
async def test_a_stale_page_never_replaces_the_newer_one_the_session_holds() -> None:
    model, records = FakeTextModel(), list[TurnRecord]()
    turns = make_service(model, records)

    first = await turns.handle(
        TurnRequest(site_id=SITE, message="hi", page=listing(BY_PRICE[::-1], rev=200))
    )
    late = listing(BY_PRICE, rev=100)  # read before the page above, arriving after it
    await turns.handle(
        TurnRequest(site_id=SITE, session_id=first.session_id, message="the first?", page=late)
    )
    await turns.handle(
        TurnRequest(site_id=SITE, session_id=first.session_id, message="and the second?")
    )

    sent = [call[1][-1].content for call in model.calls]
    assert [at(text, 1) for text in sent] == [["NB-PH-008"]] * 3
    assert [r.page_source for r in records] == ["request", "session", "session"]
