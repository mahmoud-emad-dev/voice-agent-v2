"""compare_products: exact SKUs end-to-end, facts only, unknown kept unknown."""

from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from tests.test_tools import CATALOG, VOCAB, call, session, tools
from tests.test_turn_service import make_service
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.interaction import InteractionDispatcher
from vagent.application.ports import ToolCall
from vagent.application.services.comparison import resolve_comparison
from vagent.application.tools.comparison import COMPARISON_TOOLS
from vagent.application.tools.price_words import price_words
from vagent.application.tools.runner import ToolRunner
from vagent.application.tools.shop import SHOP_TOOLS
from vagent.application.tools.spec import ToolContext
from vagent.domain.comparison import ComparisonState
from vagent.domain.events import ComparisonShown
from vagent.domain.page import PageState
from vagent.domain.reviews import ReviewBook
from vagent.domain.sessions import RecommendationSet
from vagent.domain.turns import TurnRequest
from vagent.domain.ui_commands import (
    FilterComparison,
    PreviousComparisonCriterion,
    ShowComparison,
    ShowProducts,
    UICommand,
)
from vagent.observability.measurement import TurnRecord

pytestmark = pytest.mark.anyio
SONY, BOSE, BOSE_2 = "NB-HP-002", "NB-SP-004", "NB-SP-003"


class Storefront:
    """KITRA's published JSON: a vs index and per-product spec rows [label, label_ar, value]."""

    def __init__(self, files: dict[str, Any]) -> None:
        self.files, self.paths = files, list[str]()

    async def json(self, path: str) -> Any:
        self.paths.append(path)
        return self.files.get(path)


async def resolve(ids: list[str], criteria: list[str], storefront: Any = None) -> Any:
    return await resolve_comparison(
        CATALOG, ids, criteria, "guided", comparison_id="CMP-1", lang="en",
        commerce=None, storefront=storefront,
    )  # fmt: skip


async def test_sony_vs_bose_keeps_both_exact_skus_in_order_on_every_layer() -> None:
    # Regression: a Sony vs Bose comparison once showed two Bose cards.
    t = tools(COMPARISON_TOOLS)
    args = {"product_ids": f"{SONY},{BOSE}", "criteria": "battery,price"}
    result = await call(t, "compare_products", args)
    assert result["product_ids"] == [SONY, BOSE]
    assert [p["product_id"] for p in result["products"]] == [SONY, BOSE]
    sony, bose = (p["price"] for p in result["products"])
    assert f"is {price_words(abs(sony - bose), 'en')} cheaper" in result["price_words"]
    (command,) = InteractionDispatcher(catalog=CATALOG, currency="SAR", page=None).on_events(
        t.executions[-1].events
    )
    assert isinstance(command, ShowComparison)
    assert [p.product_id for p in command.products] == [SONY, BOSE]
    assert command.criteria == ["battery_life", "price"]  # alias "battery" made canonical


async def test_duplicate_or_unknown_skus_are_refused_without_a_ui_event() -> None:
    t = tools(COMPARISON_TOOLS)
    for ids in (f"{BOSE},{BOSE}", f"{SONY},nope", SONY):
        result = await call(t, "compare_products", {"product_ids": ids, "criteria": "price"})
        assert result["error"] == "unknown_product" and not t.executions[-1].events


async def test_specs_are_normalised_and_missing_values_stay_unknown() -> None:
    store = Storefront(
        {
            f"p/{BOSE}.json": {"specs": [["Weight", "الوزن", "540 Grams"], ["ANC", "", "N/A"]]},
            "vs/index.json": [{"skus": [BOSE, SONY], "slug": "bose-vs-sony"}],
        }
    )
    comparison = await resolve([SONY, BOSE], ["battery_life", "weight", "anc"], store)
    rows = {r.criterion: r.values for r in comparison.rows}
    assert rows["battery_life"] == ["30 h", "12 h"]
    assert rows["weight"] == [None, "540 g"]  # Sony has no weight: unknown, never invented
    assert rows["noise_cancellation"] == ["Yes", None]  # "N/A" is unknown, not "No"
    assert comparison.article_url == "#vs/bose-vs-sony"  # either SKU order finds the article
    assert comparison.native_url == f"#compare/{SONY},{BOSE}"
    assert await resolve([SONY, BOSE_2], ["price"]) is not None  # no storefront: still works


async def test_an_arabic_comparison_shows_the_arabic_value_when_the_page_has_one() -> None:
    store = Storefront(
        {
            f"p/{BOSE}.json": {
                "specs": [
                    ["Aware mode", "وضع الوعي", "Yes with Aware mode", "نعم، مع وضع الوعي"],
                    ["Weight", "الوزن", "540 Grams"],
                ]
            }
        }
    )
    comparison = await resolve_comparison(
        CATALOG, [SONY, BOSE], ["aware_mode", "weight"], "guided", comparison_id="CMP-1",
        lang="ar", commerce=None, storefront=store,
    )  # fmt: skip
    rows = {r.criterion: r.values for r in comparison.rows}
    assert rows["aware_mode"] == [None, "نعم، مع وضع الوعي"]
    assert rows["weight"] == [None, "540 g"]  # no Arabic value: the English one, never blank


async def test_controls_need_the_open_comparison_id() -> None:
    t = tools(COMPARISON_TOOLS)
    result = await call(t, "focus_criterion", {"comparison_id": "CMP-x", "criterion": "price"})
    assert result["error"] == "unknown_section" and not t.executions[-1].events


def test_schema_refuses_cards_that_do_not_match_the_skus() -> None:
    adapter: TypeAdapter[UICommand] = TypeAdapter(UICommand)
    card = {"name": "x", "price": 1, "currency": "SAR", "image": None, "stock_status": None}
    base = {
        "type": "show_comparison", "comparison_id": "CMP-1", "product_ids": [SONY, BOSE],
        "criteria": ["price"], "presentation": "quick",
        "rows": [{"criterion": "price", "values": ["1", "1"]}],
    }  # fmt: skip
    good = [card | {"product_id": SONY}, card | {"product_id": BOSE}]
    assert adapter.validate_python(base | {"products": good})
    with pytest.raises(ValidationError):
        adapter.validate_python(base | {"products": [good[1], good[1]]})


REVIEWS = ReviewBook.model_validate(
    {
        "pairs": [
            {
                "skus": [BOSE, SONY],
                "researched": "2026-12-07",
                "sources": [{"title": "RTINGS", "url": "https://rtings.example/a"}],
                "criteria": [
                    {
                        "key": "comfort",
                        "label": {"en": "Comfort · reviewer", "ar": "الراحة حسب المراجعة"},
                        "values": [
                            {"en": "Comfort edge", "ar": "أريح لدى أغلب المجربين"},
                            {"en": "Check the seal", "ar": "جرّب إحكام الوسادات"},
                        ],
                    },
                    {
                        "key": "battery_life",
                        "label": {"en": "Battery · review", "ar": "البطارية حسب المراجعة"},
                        "values": [{"en": "1 h", "ar": "1"}, {"en": "2 h", "ar": "2"}],
                    },
                ],
                "advice": [
                    {
                        "sku": BOSE,
                        "when": {"en": "Pressure", "ar": "ضغط"},
                        "tradeoff": {"en": "Less isolation", "ar": "عزل أقل"},
                    }
                ],
                "faq": [
                    {
                        "q": {"en": "With glasses?", "ar": "مع نظارة؟"},
                        "a": {"en": "Start with Bose", "ar": "ابدأ ببوز"},
                    }
                ],
            }
        ]
    }
)


async def test_review_findings_fill_only_unknown_criteria_with_their_source_in_the_label() -> None:
    ctx = ToolContext(
        site_id="demo-electronics", session=session(), lang="ar", catalog=CATALOG, reviews=REVIEWS
    )
    t = ToolRunner(COMPARISON_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    args = {"product_ids": f"{SONY},{BOSE}", "criteria": "comfort,battery_life"}
    result = await call(t, "compare_products", args)
    rows = {r["criterion"]: r for r in result["rows"]}
    # Asked Sony first: the pair stored Bose first, so the values follow the asked order.
    assert rows["comfort"]["values"] == ["جرّب إحكام الوسادات", "أريح لدى أغلب المجربين"]
    assert rows["comfort"]["label_ar"] == "الراحة حسب المراجعة"
    assert rows["battery_life"]["values"] == ["30 h", "12 h"]  # the specs win where they speak
    assert result["review"]["sources"] == ["RTINGS"] and "reviewers" in result["review"]["basis"]
    assert result["review"]["advice"][0] == {
        "product_id": BOSE,
        "when": "ضغط",
        "tradeoff": "عزل أقل",
    }
    (command,) = InteractionDispatcher(catalog=CATALOG, currency="SAR", page=None).on_events(
        t.executions[-1].events
    )
    assert isinstance(command, ShowComparison) and not hasattr(command, "review")
    plain = await call(tools(COMPARISON_TOOLS), "compare_products", args)
    assert "review" not in plain and {r["criterion"]: r for r in plain["rows"]}["comfort"][
        "values"
    ] == [None, None]


async def test_products_named_by_the_visitor_are_compared_and_become_the_listing() -> None:
    t = tools(COMPARISON_TOOLS + SHOP_TOOLS)
    await call(t, "search_products", {"query": "Bose SoundLink"})  # a lookup by name
    names = {"product_ids": "Sony WH-1000XM3, Bose SoundLink Flex", "criteria": "price"}
    result = await call(t, "compare_products", names, "c2")
    assert result["product_ids"] == [SONY, BOSE]
    ambiguous = {"product_ids": f"{SONY},Bose SoundLink", "criteria": "price"}
    assert (await call(t, "compare_products", ambiguous, "c3"))["error"] == "unknown_product"
    d = InteractionDispatcher(catalog=CATALOG, currency="SAR", page=None)
    (listing,) = d.on_events(t.executions[0].events)
    assert isinstance(listing, ShowProducts) and listing.product_ids != [SONY, BOSE]
    pair, comparison = d.on_events(t.executions[1].events)
    # The lookup's listing does not stay behind the comparison: the listing is the pair.
    assert isinstance(pair, ShowProducts) and pair.product_ids == [SONY, BOSE]
    assert pair.match_policy == "exact_ids" and isinstance(comparison, ShowComparison)
    assert d.recommended == [SONY, BOSE]


async def test_a_product_looked_up_carries_its_review_findings_against_the_other() -> None:
    ctx = ToolContext(
        site_id="demo-electronics", session=session(), lang="en", catalog=CATALOG, reviews=REVIEWS
    )
    t = ToolRunner(SHOP_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)
    (review,) = (await call(t, "get_product", {"product_id": BOSE}))["reviews"]
    assert review["against"].startswith(SONY) and review["sources"] == ["RTINGS"]
    assert review["findings"][0] == "Comfort · reviewer: Comfort edge (other: Check the seal)"
    assert review["advice"] == ["Pressure — Less isolation"]
    assert review["faq"] == ["With glasses? → Start with Bose"]  # a follow-up's answer
    plain = await call(tools(), "get_product", {"product_id": BOSE})
    assert "reviews" not in plain


async def test_an_unclear_name_beside_an_exact_one_means_the_product_of_the_same_kind() -> None:
    t = tools(COMPARISON_TOOLS)
    # "Apple AirPods" is the Pro earbuds or the Max headphones: beside Sony headphones, the Max.
    found = await call(
        t, "compare_products", {"product_ids": f"{SONY}, Apple AirPods", "criteria": "price"}
    )
    assert found["product_ids"] == [SONY, "NB-HP-001"]
    alone = {"product_ids": "Apple AirPods, Bose SoundLink", "criteria": "price"}
    refused = await call(t, "compare_products", alone, "c2")
    assert refused["error"] == "unknown_product" and "NB-EB-001" in refused["hint"]


async def test_previous_and_next_step_the_comparison_on_screen_whatever_id_is_sent() -> None:
    open_one = ComparisonState(
        comparison_id="CMP-open", product_ids=[SONY, BOSE], criteria=["price", "weight"],
        presentation="guided",
    )  # fmt: skip
    page = PageState(view="compare", route="/", comparison=open_one)
    t = tools(COMPARISON_TOOLS, sess=session().model_copy(update={"page": page}))
    # The model sent the id of a comparison it had just opened again: the one on screen moves.
    await call(t, "previous_comparison_criterion", {"comparison_id": "CMP-reopened"})
    (back,) = InteractionDispatcher(catalog=CATALOG, currency="SAR", page=None).on_events(
        t.executions[-1].events
    )
    assert isinstance(back, PreviousComparisonCriterion) and back.comparison_id == "CMP-open"


async def test_only_the_differences_filters_the_comparison_on_screen() -> None:
    open_one = ComparisonState(
        comparison_id="CMP-open", product_ids=[SONY, BOSE], criteria=["price", "weight"],
        presentation="guided",
    )  # fmt: skip
    page = PageState(view="compare", route="/", comparison=open_one)
    t = tools(COMPARISON_TOOLS, sess=session().model_copy(update={"page": page}))
    await call(t, "filter_comparison", {"comparison_id": "CMP-other"})
    dispatcher = InteractionDispatcher(catalog=CATALOG, currency="SAR", page=None)
    (only,) = dispatcher.on_events(t.executions[-1].events)
    assert only.model_dump(exclude={"surface"}) == {
        "type": "filter_comparison", "comparison_id": "CMP-open", "differences_only": True,
    }  # fmt: skip
    await call(
        t, "filter_comparison", {"comparison_id": "CMP-open", "differences_only": False}, "c2"
    )
    (every,) = dispatcher.on_events(t.executions[-1].events)
    assert isinstance(every, FilterComparison) and every.differences_only is False


@pytest.mark.anyio
async def test_a_turn_controls_the_comparison_its_own_page_says_is_open() -> None:
    records: list[TurnRecord] = []
    step = ToolCall("c", "previous_comparison_criterion", {"comparison_id": "CMP-open"})
    model = FakeTextModel(scripts=[[[step], "Back to price."]])
    open_one = ComparisonState(
        comparison_id="CMP-open", product_ids=[SONY, BOSE], criteria=["price", "weight"],
        presentation="guided",
    )  # fmt: skip
    page = PageState(view="compare", route="/", lang="en", comparison=open_one)

    # The first page the session sees: the tools must read it, not the session's older one.
    result = await make_service(model, records, tools=True).handle(
        TurnRequest(site_id="demo-electronics", message="previous", page=page)
    )

    assert records[0].tool_calls[0].status == "ok"
    assert [c.type for c in result.ui] == ["previous_comparison_criterion"]


async def test_comparing_the_pair_on_screen_shows_it_again_under_its_own_id() -> None:
    open_one = ComparisonState(
        comparison_id="CMP-open", product_ids=[SONY, BOSE], criteria=["price", "weight"],
        presentation="guided",
    )  # fmt: skip
    page = PageState(view="compare", route="/", comparison=open_one)
    t = tools(COMPARISON_TOOLS, sess=session().model_copy(update={"page": page}))
    # "Bring it back" (or a "next" taken for a new request): the same comparison is shown
    # again, so the widget resumes it on its row; a fresh id would reset or replace it.
    args = {"criteria": "price", "presentation": "guided"}
    result = await call(t, "compare_products", {"product_ids": f"{BOSE},{SONY}", **args})
    assert result["comparison_id"] == "CMP-open" and "shown again" in result["note"]
    (shown,) = t.executions[-1].events
    assert isinstance(shown, ComparisonShown) and shown.comparison.comparison_id == "CMP-open"
    other = await call(t, "compare_products", {"product_ids": f"{SONY},{BOSE_2}", **args}, "c2")
    assert other["comparison_id"] != "CMP-open" and t.executions[-1].events


def _after_recommending(ids: tuple[str, ...], message: str) -> Any:
    made = RecommendationSet(set_id="r1", product_ids=ids, turn_id="t1", at_message=0)
    sess = session().model_copy(update={"recommendation": made})
    ctx = ToolContext(
        site_id="demo-electronics", session=sess, lang="en", message=message, catalog=CATALOG
    )
    return ToolRunner(COMPARISON_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)


async def test_the_second_after_one_recommendation_is_asked_not_taken_from_the_page() -> None:
    pair = {"product_ids": f"{SONY},{BOSE}", "criteria": "price"}
    refused = await call(
        _after_recommending((SONY,), "compare the first and the second"), "compare_products", pair
    )
    assert refused["error"] == "unknown_product" and "Ask which" in refused["hint"]
    # Named by the visitor, or both recommended: compared as asked.
    bose = CATALOG.get(BOSE).name.en
    named = await call(
        _after_recommending((SONY,), f"compare the first with the second, {bose}"),
        "compare_products",
        pair,
    )
    assert "error" not in named
    both = await call(
        _after_recommending((SONY, BOSE), "compare the first and the second"),
        "compare_products",
        pair,
    )
    assert "error" not in both


async def test_unrelated_products_nobody_named_are_asked_about_not_compared() -> None:
    # The turn naming the pair was lost; "which one is better for travel?" then
    # compared headphones with a camera the model took from the page.
    ps5 = "NB-GC-001"
    pair = {"product_ids": f"{SONY},{ps5}", "criteria": "price"}
    sess = session()
    ctx = ToolContext(
        site_id="demo-electronics",
        session=sess,
        lang="en",
        message="Which one is better for travel?",
        catalog=CATALOG,
    )
    refused = await call(ToolRunner(COMPARISON_TOOLS, max_rounds=3).for_turn(ctx, VOCAB),
                         "compare_products", pair)  # fmt: skip
    assert refused["error"] == "unknown_product" and "ask which products" in refused["hint"]
    # Asked for by name, a cross-kind comparison is made.
    names = f"compare the {CATALOG.get(SONY).name.en} and the {CATALOG.get(ps5).name.en}"
    asked = ToolContext(
        site_id="demo-electronics", session=sess, lang="en", message=names, catalog=CATALOG
    )
    made = await call(ToolRunner(COMPARISON_TOOLS, max_rounds=3).for_turn(asked, VOCAB),
                      "compare_products", pair)  # fmt: skip
    assert "error" not in made
