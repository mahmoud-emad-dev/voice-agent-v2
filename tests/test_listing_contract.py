"""How a search reaches the site's listing, and the agent's own order beside the page's.

- show_products uses the site's own listing (`filter`) whenever its filters and order
  can say the same, and exactly the agent's products (`exact_ids`) only as a last resort;
- several categories asked together are one native listing; the recommendation is framed in it;
- deals (on_sale) are a real filter, never dropped;
- the turn's recommendation set is kept with the session and read back as "your order",
  apart from the page's screen order;
- the widget's acks carry the ids shown and missing.
"""

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from tests.test_interaction import CATALOG, kitra  # noqa: F401  (fixture)
from tests.test_page_context import LISTING
from tests.test_turn_service import make_service
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.interaction import InteractionDispatcher
from vagent.application.page_context import RecentSet, render_page
from vagent.application.services.catalog import CatalogService
from vagent.application.tools.shop import SearchProductsArgs, SearchProductsResult, search_products
from vagent.application.tools.spec import ToolContext
from vagent.domain.events import ProductsFound, SearchFilters
from vagent.domain.page import HostCapabilities, PageState
from vagent.domain.sessions import Scope, Session
from vagent.domain.turns import TurnRequest, UIAck
from vagent.domain.ui_commands import HighlightProducts, ShowProducts
from vagent.observability.measurement import TurnRecord

KITRA_HOST = HostCapabilities(
    filters=["query", "category", "brand", "min_price", "max_price", "in_stock", "on_sale"],
    sorts=["featured", "price_asc", "price_desc", "newest"],
    exact_ids=True,
    page_size=16,
)
NO_WORDS = KITRA_HOST.model_copy(update={"filters": KITRA_HOST.filters[1:]})
IDS = ["NB-PH-003", "NB-PH-002"]
SHOP = Scope(tenant_id="demo", site_id="demo-electronics")


def shown(
    search: SearchFilters, caps: HostCapabilities | None = KITRA_HOST, **found: Any
) -> ShowProducts:
    page = PageState(view="listing", route="/shop", capabilities=caps)
    event = ProductsFound(search=search, product_ids=IDS, total=2, **found)
    dispatcher = InteractionDispatcher(CATALOG, "SAR", page)
    # A whole category waits for the reply: it opens unless the agent asks something first.
    (show, *_) = dispatcher.on_events([event]) or dispatcher.on_speech("Here they are.", final=True)
    assert isinstance(show, ShowProducts)
    return show


@pytest.mark.parametrize(
    ("search", "by_query", "policy"),
    [
        # Filters and an order the listing has: its own listing (it may list more).
        (SearchFilters(category="smartphones", brand="samsung", sort="price_asc"), False, "filter"),
        (SearchFilters(max_price=1500, on_sale=True), False, "filter"),
        (SearchFilters(category="smartphones,headphones"), False, "filter"),
        # Search words: the host's literal word search listed "0 products" for what the
        # agent's retrieval found, so its products are listed exactly.
        (SearchFilters(query="noise cancelling", category="smartphones"), True, "exact_ids"),
        # An order or a filter it lacks: exactly the agent's products, in its order.
        (SearchFilters(category="smartphones", sort="rating"), False, "exact_ids"),
        (SearchFilters(category="smartphones", color="black"), False, "exact_ids"),
    ],
)
def test_the_listing_is_the_sites_filters_only_when_they_can_say_the_same(
    search: SearchFilters, by_query: bool, policy: str
) -> None:
    assert shown(search, by_query=by_query).match_policy == policy


def test_a_host_without_exact_lists_or_with_fewer_filters_is_planned_by_what_it_has() -> None:
    brand_only = HostCapabilities(filters=["brand"], sorts=["featured"], exact_ids=True)
    no_exact = HostCapabilities(filters=["brand"], sorts=["featured"], exact_ids=False)
    on_sale = SearchFilters(brand="samsung", on_sale=True)

    assert shown(on_sale, brand_only).match_policy == "exact_ids"
    assert shown(on_sale, no_exact).match_policy == "filter"  # its closest; the ack names misses
    assert shown(SearchFilters(query="x"), None).match_policy == "exact_ids"
    assert shown(SearchFilters(query="x"), NO_WORDS).match_policy == "exact_ids"
    assert shown(SearchFilters(category="smartphones"), NO_WORDS, by_query=True).match_policy == (
        "exact_ids"
    )
    assert shown(SearchFilters(brand="samsung"), None).match_policy == "filter"


@pytest.mark.anyio
async def test_deals_are_a_filter_of_the_search_and_of_the_page(kitra: CatalogService) -> None:  # noqa: F811
    session = Session(
        session_id="s" * 16, tenant_id="test", site_id="kitra", created_at=datetime.now(UTC)
    )
    ctx = ToolContext("kitra", session, "en", catalog=kitra)
    output = await search_products(SearchProductsArgs(on_sale=True, limit=10), ctx)
    result = output.result
    assert isinstance(result, SearchProductsResult) and result.applied["on_sale"] is True
    assert result.total == sum(p.on_sale for p in kitra.catalog.products) > 0
    assert all(p.was is not None for p in result.products)
    (event,) = output.events
    assert isinstance(event, ProductsFound) and event.search.on_sale and not event.browse


def test_the_recommendation_is_the_reply_order_else_the_result_order() -> None:
    ids = [*IDS, "NB-PH-001"]
    found = ProductsFound(search=SearchFilters(max_price=5000), product_ids=ids, total=9)
    page = PageState(view="listing", route="/shop", capabilities=KITRA_HOST)
    live = InteractionDispatcher(CATALOG, "SAR", page, live_cues=True)
    initial, candidates = live.on_events([found])
    assert isinstance(initial, ShowProducts) and initial.match_policy == "filter"
    assert isinstance(candidates, HighlightProducts) and candidates.product_ids == ids

    text = InteractionDispatcher(CATALOG, "SAR", page)
    text.on_events([found])
    assert text.recommended == ids
    expected = [ids[2], ids[0], ids[1]]
    reply = ", then ".join(CATALOG.get(i).name.en for i in expected)
    (highlight,) = text.on_reply(reply, final=True)  # framed in the listing; no new page
    assert isinstance(highlight, HighlightProducts)
    assert highlight.product_ids == text.recommended == expected

    browse = InteractionDispatcher(CATALOG, "SAR", None)
    found = ProductsFound(
        search=SearchFilters(category="smartphones"), product_ids=IDS, total=9, browse=True
    )
    browse.on_events([found])
    assert browse.recommended == []


@pytest.mark.anyio
async def test_headphones_and_phones_is_one_native_listing_with_the_picks_framed_in_it(
    kitra: CatalogService,  # noqa: F811
) -> None:
    session = Session(
        session_id="s" * 16, tenant_id="test", site_id="kitra", created_at=datetime.now(UTC)
    )
    ctx = ToolContext("kitra", session, "en", catalog=kitra, message="headphones and phones")
    args = SearchProductsArgs(category="audio-headphones", category_2="phones", limit=10)
    output = await search_products(args, ctx)
    (event,) = output.events
    assert isinstance(event, ProductsFound) and not event.browse
    assert event.search.category == "audio-headphones,phones"
    every = [
        p for p in kitra.catalog.products if p.category in ("audio-headphones", "phones-smartphone")
    ]
    assert event.total == len(every) > 10

    page = PageState(view="listing", route="/shop", capabilities=KITRA_HOST)
    turn = InteractionDispatcher(kitra, "SAR", page)
    (listing,) = turn.on_events([event])
    assert isinstance(listing, ShowProducts) and listing.match_policy == "filter"
    picks = [event.product_ids[4], event.product_ids[0], event.product_ids[7]]
    reply = "I'd take " + ", then ".join(kitra.get(i).name.en for i in picks)
    (highlight,) = turn.on_reply(reply, final=True)
    assert isinstance(highlight, HighlightProducts) and highlight.product_ids == picks


def test_the_agents_order_is_read_apart_from_the_screen_order() -> None:
    page = render_page(
        LISTING,
        CATALOG,
        "lines_v1",
        max_items=8,
        recommended=RecentSet(("NB-PH-005", "NB-PH-001"), 0),
    ).text
    agent = page.split("your recommendation (your last reply)", 1)[1]
    assert agent.index("1. NB-PH-005") < agent.index("2. NB-PH-001")
    assert 'the second one" means this order' in page and "screen order" in page
    # Past the agent's own list ("the first and the second" after one pick): ask, not the page.
    assert "one beyond these 2 is unclear: ask, never take it from the page or search cards" in page
    assert "turns ago" not in page
    older = render_page(LISTING, CATALOG, "lines_v1", 8, recommended=RecentSet(("NB-PH-005",), 2))
    assert "your recommendation (2 turns ago)" in older.text


@pytest.mark.anyio
async def test_a_turns_recommendation_is_kept_and_read_on_the_next_turn() -> None:
    model, records = FakeTextModel(), list[TurnRecord]()
    turns = make_service(model, records)
    page = LISTING.model_copy(update={"rev": 7})
    first = await turns.handle(TurnRequest(site_id="demo-electronics", message="hi", page=page))
    session = await turns._sessions.get(SHOP, first.session_id)
    assert session is not None
    await turns.remember_recommendation(session.key, "t1", ["NB-PH-005", "NB-PH-001"], page)
    await turns.remember_recommendation(session.key, "t2", [], page)  # none: the set stays
    stored = await turns._sessions.get(SHOP, first.session_id)
    assert stored is not None and stored.recommendation is not None
    made = stored.recommendation
    assert (made.set_id, made.product_ids, made.turn_id, made.page_rev) == (
        "R-t1",
        ("NB-PH-005", "NB-PH-001"),
        "t1",
        7,
    )

    await turns.handle(
        TurnRequest(site_id="demo-electronics", session_id=first.session_id, message="the second?")
    )
    context = str(model.calls[-1])
    assert "your recommendation (your last reply)" in context
    assert context.index("1. NB-PH-005") < context.index("2. NB-PH-001")


def test_acks_carry_the_products_shown_and_missing() -> None:
    ack = UIAck.model_validate(
        {
            "seq": 0,
            "type": "show_products",
            "status": "partial",
            "detail": "2/3 shown",
            "ms": 412.0,
            "shown": ["KT-033", "KT-034"],
            "missing": ["KT-999"],
            "policy": "exact_ids",
            "cards_visible": False,
        }
    )
    assert ack.missing == ["KT-999"] and ack.cards_visible is False
    for status in ("cancelled", "skipped"):
        assert UIAck(seq=0, type="highlight_products", status=status).status == status
    with pytest.raises(ValidationError):
        UIAck(seq=0, type="show_products", status="done", shown=["<script>"])


def test_a_highlight_ack_carries_its_timing_source_and_bounded_steps() -> None:
    steps = [{"id": "KT-035", "n": 1, "skew_ms": 42.0}, {"id": "KT-033", "n": 2, "skew_ms": 18.0}]
    ack = UIAck.model_validate(
        {
            "seq": 1,
            "type": "highlight_products",
            "status": "done",
            "shown": ["KT-035", "KT-033"],
            "timing": {"source": "playback", "steps": steps, "paused_ms": 300.0},
        }
    )
    assert ack.timing is not None and ack.timing.source == "playback"
    assert [s.n for s in ack.timing.steps] == [1, 2]
    for bad in (
        {"source": "guess", "steps": []},
        {"source": "paced", "steps": [{"id": "KT-1", "n": 11, "skew_ms": 0}]},
        {"source": "paced", "steps": [{"id": "KT-1", "n": 1, "skew_ms": 0}] * 11},
    ):
        with pytest.raises(ValidationError):
            UIAck(seq=0, type="highlight_products", status="done", timing=bad)
