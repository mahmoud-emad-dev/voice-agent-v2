"""Retrieval behind the shop tools: live facts, evidence, explicit degrade, startup wiring."""

import asyncio
import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest

from vagent.application.ports import EmbeddingInfo, Embeddings, EmbedTask, ModelError
from vagent.application.retrieval.dense import build_index
from vagent.application.retrieval.documents import product_docs
from vagent.application.retrieval.profile import RetrievalProfile
from vagent.application.retrieval.service import (
    DenseLeg,
    SiteRetrieval,
    policy_retriever,
    product_retriever,
)
from vagent.application.retrieval.text import tokens
from vagent.application.services.catalog import CatalogError, CatalogService
from vagent.application.services.facts import build_book
from vagent.application.tools.comparison import CompareProductsArgs, compare_products
from vagent.application.tools.shop import (
    GetPolicyArgs,
    SearchProductsArgs,
    get_policy,
    search_products,
)
from vagent.application.tools.spec import ToolContext
from vagent.bootstrap import load_catalogs, load_policies, load_sites
from vagent.domain.sessions import Session

SITES = load_sites()
POLICIES = load_policies(SITES)["demo-electronics"]
LEXICAL = RetrievalProfile(
    name="products-lexical", version="v1", unit="product", template="full_v1",
    filter_extraction="tool_args", lexical={"depth": 10},
)  # fmt: skip
POLICY_LEXICAL = RetrievalProfile(name="policies-lexical", version="v1", unit="policy", top_k=3)


def fresh_catalog() -> CatalogService:
    return load_catalogs(SITES)["demo-electronics"]


def context(
    catalog: CatalogService, retrieval: SiteRetrieval | None, message: str = ""
) -> ToolContext:
    session = Session(
        session_id="s" * 16,
        tenant_id="demo",
        site_id="demo-electronics",
        created_at=datetime.now(UTC),
    )
    return ToolContext(
        site_id="demo-electronics",
        session=session,
        lang="en",
        message=message,
        catalog=catalog,
        policies=POLICIES,
        retrieval=retrieval,
    )


def lexical(catalog: CatalogService) -> SiteRetrieval:
    return SiteRetrieval(
        product_retriever(catalog, LEXICAL),
        policy_retriever(POLICIES, POLICY_LEXICAL),
    )


def run_search(ctx: ToolContext, **args: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    output = asyncio.run(search_products(SearchProductsArgs(**args), ctx))
    return output.result.model_dump(exclude_none=True), output.trace


def test_search_ranks_inside_the_tool_filters_and_cites_its_evidence() -> None:
    catalog = fresh_catalog()
    result, trace = run_search(
        context(catalog, lexical(catalog)), query="noise cancelling", category="headphones"
    )
    assert result["products"] and result["applied"]["sort"] == "relevance"
    assert all(catalog.get(p["id"]).category == "headphones" for p in result["products"])
    assert trace is not None and trace["filter_source"] == "tool_args"
    items = trace["evidence"]["items"]
    assert [i["id"] for i in items] == [p["id"] for p in result["products"]]
    assert items[0]["rank"] == 1 and items[0]["source"] and items[0]["version"]
    assert set(trace["latency_ms"]) >= {"normalize", "filters", "lexical", "fusion", "total"}


@pytest.mark.parametrize("with_retrieval", [True, False])
def test_storage_and_budget_hold_on_the_same_variant(with_retrieval: bool) -> None:
    # "Samsung 512 GB under 4000": the S22 Ultra's 512 GB variant is 3254 (its 256 GB one is
    # 2902); the S23 Ultra's 512 GB is 5199. Quote the 512 GB price, not the cheapest one.
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog) if with_retrieval else None)
    args: dict[str, Any] = {"brand": "Samsung", "storage_gb": 512, "max_price": 4000}
    if with_retrieval:
        args["query"] = "Samsung"  # free text goes through the retrieval ladder
    result, _ = run_search(ctx, **args)

    assert [p["id"] for p in result["products"]] == ["NB-PH-002"]
    assert result["products"][0]["price"] == 3254
    assert result["products"][0]["variant"] == {"storage": "512"}
    assert result["applied"]["storage_gb"] == 512
    over, _ = run_search(ctx, brand="Samsung", storage_gb=512, max_price=3000)
    assert over["total"] == 0  # the 256 GB variant under 3000 does not count


def test_constraints_the_visitor_stated_apply_when_the_model_leaves_them_out() -> None:
    # Recorded failure r-10: the model searched "Galaxy S Pen" with only a price, and the
    # listing showed a watch and earbuds next to the phone.
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog), message="Galaxy phone with S Pen under 3500")
    result, trace = run_search(ctx, query="Galaxy S Pen", max_price=3500)

    assert result["products"]
    assert all(catalog.get(p["id"]).category == "smartphones" for p in result["products"])
    assert result["applied"]["category"] == "smartphones"
    assert trace is not None and trace["filters"]["category"] == ["smartphones"]


@pytest.mark.parametrize(
    ("message", "query"),
    [
        ("a case for my Samsung phone", "case"),  # accessory: the device is not the product
        ("I want a phone and earbuds", "earbuds"),  # two kinds named: no one category
        ("I have a Samsung phone, I need earbuds", "earbuds"),  # the phone is not the search
    ],
)
def test_stated_constraints_never_narrow_to_the_wrong_product(message: str, query: str) -> None:
    catalog = fresh_catalog()
    result, _ = run_search(context(catalog, lexical(catalog), message=message), query=query)
    assert "brand" not in result["applied"] and result["applied"].get("category") != "smartphones"


def test_the_model_arguments_win_over_the_words() -> None:
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog), message="Samsung phone under 3000")
    result, _ = run_search(ctx, query="buds", category="earbuds", max_price=500)
    assert result["applied"]["category"] == "earbuds" and result["applied"]["max_price"] == 500
    assert "brand" not in result["applied"]  # the message is about a phone, not this search


def test_a_budget_for_another_product_stays_with_it() -> None:
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog), message="a phone over 2000 and the cheapest charger")
    result, _ = run_search(ctx, query="charger", category="chargers")
    assert "min_price" not in result["applied"] and result["products"]


def test_prices_and_stock_come_from_the_catalog_not_the_index() -> None:
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog))  # index built at the snapshot's prices
    before, _ = run_search(ctx, query="Galaxy S23 Ultra")
    s23 = catalog.get("NB-PH-001")
    assert before["products"][0] == {**before["products"][0], "id": s23.id, "price": s23.price}
    sold_out = {"price": 3999.0, "variants": [], "stock_status": "outofstock"}
    repriced = s23.model_copy(update=sold_out)
    products = [repriced if p.id == s23.id else p for p in catalog.catalog.products]
    catalog._catalog = catalog.catalog.model_copy(update={"products": products})
    catalog._by_id[s23.id] = repriced
    after, _ = run_search(ctx, query="Galaxy S23 Ultra")
    first = after["products"][0]
    assert first["id"] == s23.id and first["price"] == 3999.0 and first["stock"] == "out_of_stock"


def test_an_unsold_kind_of_product_returns_nothing_with_the_reason() -> None:
    catalog = fresh_catalog()
    result, trace = run_search(context(catalog, lexical(catalog)), query="عندكم ثلاجات؟")
    assert result["products"] == [] and "does not sell" in result["note"]
    assert trace is not None and trace["evidence"]["abstained"]


@pytest.mark.parametrize(
    ("query", "term"),
    [
        ("Samsung Galaxy S93 Ultra", "s93"),
        ("Tesla Model 3", "model 3"),
    ],
)
def test_search_flags_unsold_models_without_removing_ranked_alternatives(
    query: str, term: str
) -> None:
    catalog = fresh_catalog()
    result, trace = run_search(context(catalog, lexical(catalog)), query=query)

    assert result["not_found"] == [term]
    assert trace is not None
    alternatives = [p["id"] for p in result["products"]]
    assert alternatives and alternatives == [i["id"] for i in trace["evidence"]["items"]]


def test_free_text_can_name_an_unsold_brand() -> None:
    catalog = fresh_catalog()
    result, _ = run_search(context(catalog, lexical(catalog)), query="Lenovo laptop")
    assert result["not_found"] == ["Lenovo"]


@pytest.mark.parametrize(
    ("query", "product_id"),
    [
        ("Samsung Galaxy S23 Ultra", "NB-PH-001"),
        ("سامسونغ جالكسي S23", "NB-PH-001"),
        ("Samsong Galaxy S23", "NB-PH-001"),
        ("Sony WH-1000XMM3", "NB-HP-002"),
        ("case for Samsung Galaxy S93 Ultra", "NB-CS-005"),
    ],
)
def test_search_does_not_flag_recognized_items_or_compatibility_requests(
    query: str, product_id: str
) -> None:
    catalog = fresh_catalog()
    result, _ = run_search(context(catalog, lexical(catalog)), query=query)

    assert "not_found" not in result
    assert product_id in [p["id"] for p in result["products"]]


def test_a_brand_beside_other_words_does_not_fill_the_list_with_the_brand() -> None:
    """ "Nimbus Acme" found the perfume, then three of the brand's watches and wallets."""
    catalog = fresh_catalog()
    result, _ = run_search(context(catalog, lexical(catalog)), query="Sony WH-1000XM3")
    assert result["products"][0]["id"] == "NB-HP-002" and result["applied"]["brand"] == "sony"
    words = {w for p in result["products"] for w in p["name"].lower().split()}
    assert not words & {"playstation", "dualsense", "camera"}


def test_without_retrieval_or_with_a_sort_the_storefront_search_answers() -> None:
    catalog = fresh_catalog()
    sorted_result, trace = run_search(
        context(catalog, lexical(catalog)), query="laptop", sort="price_asc"
    )
    assert trace is None and sorted_result["applied"]["sort"] == "price_asc"
    plain, trace = run_search(context(catalog, None), query="laptop")
    assert trace is None and plain["products"]


def test_a_policy_question_returns_the_passages_that_answer_it() -> None:
    catalog = fresh_catalog()
    output = asyncio.run(
        get_policy(
            GetPolicyArgs(topic="payment", question="can I split the payment into 4"),
            context(catalog, lexical(catalog)),
        )
    )
    passages = output.result.model_dump()["passages"]
    assert passages and len(passages) <= 3
    assert {"policy:payment#split-in-4", "faq:faq-12"} & {p["id"] for p in passages}
    assert output.trace is not None


def test_without_a_question_the_visitors_words_find_the_passages() -> None:
    catalog = fresh_catalog()
    words = "can I split the payment into 4"
    output = asyncio.run(
        get_policy(GetPolicyArgs(topic="shipping"), context(catalog, lexical(catalog), words))
    )
    passages = output.result.model_dump()["passages"]
    assert {"policy:payment#split-in-4", "faq:faq-12"} & {p["id"] for p in passages}
    silent = asyncio.run(
        get_policy(GetPolicyArgs(topic="shipping"), context(catalog, lexical(catalog)))
    )
    assert silent.result.model_dump()["passages"] is None


class HashEmbedder:
    """Deterministic 8-d vectors from text; can be switched to fail like a provider outage."""

    def __init__(self) -> None:
        self.info = EmbeddingInfo("fake", "hash", 8)
        self.query_calls = 0
        self.down = False
        self.rate_limited = 0  # the next n query calls answer 429
        self.retry_after_s: float | None = None

    async def embed(self, texts: Sequence[str], task: EmbedTask) -> Embeddings:
        if task == "query":
            self.query_calls += 1
            if self.down:
                raise ModelError("timeout", "no answer in 1.5 s")
            if self.rate_limited:
                self.rate_limited -= 1
                raise ModelError("rate_limited", "429", retry_after_s=self.retry_after_s)
        vectors = []
        for text in texts:
            digest = hashlib.sha256(text.encode()).digest()
            raw = [b - 127.5 for b in digest[:8]]
            norm = sum(v * v for v in raw) ** 0.5
            vectors.append([v / norm for v in raw])
        return Embeddings(vectors, len(texts))

    async def aclose(self) -> None:
        pass


def hybrid(catalog: CatalogService, embedder: HashEmbedder, budget: float = 1.0) -> SiteRetrieval:
    profile = RetrievalProfile.model_validate(
        LEXICAL.model_dump()
        | {
            "name": "products-hybrid",
            "dense": {"enabled": True, "model": "fake/hash", "dims": 8, "depth": 10},
            "fusion": {"method": "dbsf"},
        }
    )
    docs = product_docs(catalog, profile.template)
    index, _ = asyncio.run(build_index(docs, embedder, None))
    leg = DenseLeg(index, embedder)
    return SiteRetrieval(product_retriever(catalog, profile, leg, embed_retry_budget_s=budget))


def test_a_repeated_query_reuses_its_vector() -> None:
    catalog, embedder = fresh_catalog(), HashEmbedder()
    ctx = context(catalog, hybrid(catalog, embedder))
    _, first = run_search(ctx, query="wireless earbuds")
    _, again = run_search(ctx, query="wireless earbuds")
    assert embedder.query_calls == 1
    assert first is not None and first["dense_status"] == "ok"
    assert again is not None and again["dense_status"] == "cached"
    assert again["dense"] == first["dense"]


def test_a_failed_dense_leg_degrades_to_lexical_visibly() -> None:
    catalog, embedder = fresh_catalog(), HashEmbedder()
    ctx = context(catalog, hybrid(catalog, embedder))
    embedder.down = True
    result, trace = run_search(ctx, query="Galaxy S23 Ultra")
    assert result["products"][0]["id"] == "NB-PH-001"  # the lexical leg still answers
    assert trace is not None and trace["dense"] == []
    assert trace["dense_status"] == "failed" and trace["dense_error"] == "timeout"
    assert trace["degraded"] == "dense_unavailable"
    assert trace["evidence"]["degraded"] == "dense_unavailable"


def test_a_rate_limit_is_retried_within_the_budget_and_traced() -> None:
    catalog, embedder = fresh_catalog(), HashEmbedder()
    ctx = context(catalog, hybrid(catalog, embedder, budget=0.5))
    embedder.rate_limited, embedder.retry_after_s = 1, 0.01  # the provider's own delay
    _, trace = run_search(ctx, query="wireless earbuds")
    assert trace is not None and trace["dense_status"] == "ok" and trace["degraded"] is None
    assert trace["embed_attempts"] == 2 and trace["embed_wait_ms"] == 10.0
    # A delay past the budget is not waited for: the leg fails, visibly.
    embedder.rate_limited, embedder.retry_after_s = 1, 30.0
    _, trace = run_search(ctx, query="usb c charger")
    assert trace is not None and trace["embed_attempts"] == 1
    assert trace["dense_status"] == "failed" and trace["degraded"] == "dense_unavailable"


def test_a_dense_only_profile_does_not_hide_a_provider_failure() -> None:
    catalog, embedder = fresh_catalog(), HashEmbedder()
    profile = RetrievalProfile(
        name="d", version="1", unit="product", lexical={"enabled": False},
        dense={"enabled": True, "model": "fake/hash", "dims": 8},
    )  # fmt: skip
    index, _ = asyncio.run(build_index(product_docs(catalog, profile.template), embedder, None))
    retriever = product_retriever(catalog, profile, DenseLeg(index, embedder))
    embedder.down = True
    with pytest.raises(ModelError):
        asyncio.run(retriever.retrieve("earbuds"))


def test_a_product_named_in_full_is_found_even_outside_a_guessed_category() -> None:
    # The model guessed "headphones"; the shop files these under earbuds.
    catalog = fresh_catalog()
    named = "Amazon Basics Sports In-Ear Headphones with Microphone"
    result, _ = run_search(
        context(catalog, lexical(catalog)), query=f"add the {named}", category="headphones"
    )

    assert result["products"][0]["id"] == "NB-EB-012"
    assert result["note"] == "say the price of each product you name"


def test_products_that_can_be_bought_now_come_before_sold_out_ones() -> None:
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog))
    before, _ = run_search(ctx, query="noise cancelling headphones")
    first = catalog.get(before["products"][0]["id"])
    sold_out = first.model_copy(update={"variants": [], "stock_status": "outofstock"})
    products = [sold_out if p.id == first.id else p for p in catalog.catalog.products]
    catalog._catalog = catalog.catalog.model_copy(update={"products": products})
    catalog._by_id[first.id] = sold_out
    after, _ = run_search(ctx, query="noise cancelling headphones")
    stock = [(p["id"], p.get("stock")) for p in after["products"]]
    # Still listed (the visitor may want it), but after every product in stock.
    assert (first.id, "out_of_stock") in stock and stock[0][0] != first.id
    in_stock = [i for i, (_, s) in enumerate(stock) if s is None]
    assert max(in_stock) < stock.index((first.id, "out_of_stock"))


def test_a_comparison_name_that_is_not_exact_returns_the_closest_products_to_pick() -> None:
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog))
    args = CompareProductsArgs(
        product_ids="Sony WH-1000XM3, Sony headphones new one", criteria="price"
    )
    with pytest.raises(CatalogError) as refused:
        asyncio.run(compare_products(args, ctx))
    # Named back with ids to compare by, never one product substituted silently.
    assert refused.value.code == "unknown_product"
    assert "NB-HP-002 Sony WH-1000XM3" in refused.value.hint
    # The name it did resolve is named as sold, so the model never says it is missing.
    assert refused.value.hint.endswith("Found and sold: NB-HP-002 Sony WH-1000XM3.")


def test_arabic_model_words_match_the_english_words_of_product_names() -> None:
    # "بوز ألترا الجيل الثاني" is "Bose ... Ultra ... (2nd Gen)".
    arabic = set(tokens("بوز ألترا الجيل الثاني")) & set(
        tokens("Bose QC Ultra Headphones (2nd Gen)")
    )
    assert {"ultra", "2nd", "gen"} <= arabic and tokens("ايفون برو ماكس")[1:] == ["pro", "max"]


def test_in_a_category_a_query_that_only_repeats_the_brand_lists_the_whole_brand() -> None:
    """ "Samsung" as words besides brand=samsung in phones is no extra condition: ranked as free
    text it kept only the few best text matches and hid the brand's top models. Without a
    category the ranked search stays (a brand's featured mix of every kind hid its phones)."""
    catalog = fresh_catalog()
    brand = {"brand": "amazon-basics", "category": "chargers"}
    by_filters, _ = run_search(context(catalog, None), **brand)
    repeated, trace = run_search(context(catalog, lexical(catalog)), **brand, query="Amazon Basics")
    assert trace is None and repeated["total"] == by_filters["total"]
    named, trace = run_search(
        context(catalog, lexical(catalog)), category="chargers", query="Amazon Basics"
    )
    assert trace is None and named["total"] == by_filters["total"]
    _, ranked = run_search(
        context(catalog, lexical(catalog)), brand="amazon-basics", query="Amazon Basics"
    )
    assert ranked is not None


def test_a_word_no_product_text_uses_does_not_empty_a_category_listing() -> None:
    """ "bluetooth" on headphones whose texts never say it matched 0-1 products and the agent
    said there were none: the category listing fills the rest, marked as not matched."""
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog))
    result, _ = run_search(ctx, query="zorbluff", category="headphones", limit=5)
    allowed = [p for p in catalog.catalog.products if p.category == "headphones"]
    assert len(result["products"]) == min(5, len(allowed))
    assert "not matched by those words" in result["note"]
    assert "never say the shop has none" in result["note"]
    # A product the shop does not sell is still reported, not padded with others.
    unsold, _ = run_search(ctx, query="Samsung Galaxy S93 Ultra", category="smartphones")
    assert unsold["not_found"] and "not matched" not in unsold.get("note", "")


def test_a_need_that_is_also_a_category_name_stays_in_the_search() -> None:
    """ "camera" in phones is what the phone must be good at, not a phone listing without it."""
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog))
    result, trace = run_search(ctx, query="cameras", category="smartphones", limit=3)
    assert trace is not None and result["applied"]["query"] == "cameras"
    # The category itself, or one inside or above it, adds no words: a listing.
    listing, trace = run_search(ctx, query="phones", category="smartphones")
    assert trace is None and "query" not in listing["applied"]


def test_a_ranked_search_says_how_many_matched_not_how_many_it_returned() -> None:
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog))
    result, _ = run_search(ctx, query="noise", category="headphones", limit=2)
    listed = [p for p in catalog.catalog.products if p.category == "headphones"]
    assert result["returned"] == len(result["products"]) == 2
    assert result["listing_total"] == len(listed)
    assert result["returned"] < result["total"] <= len(listed)


def test_a_budget_for_two_kinds_holds_for_each_of_them_alone() -> None:
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog))
    run_search(ctx, category="headphones", category_2="earbuds", max_price=300)
    for kind in ("headphones", "earbuds"):
        again, _ = run_search(ctx, category=kind)
        assert again["applied"]["max_price"] == 300
    other, _ = run_search(ctx, category="phones")
    assert "max_price" not in other["applied"]


def test_a_brand_and_a_kind_alone_are_the_shops_listing_not_a_text_ranking() -> None:
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog))
    said, _ = run_search(ctx, query="Sony headphones", category="headphones")
    listed, _ = run_search(ctx, category="headphones", brand="Sony")
    assert said["products"] and said["products"] == listed["products"]


@pytest.mark.parametrize("said", ["a speaker for camping", "ابغى سبيكر للبر"])
def test_the_narrower_kind_the_visitor_names_is_searched(said: str) -> None:
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog), message=said)
    found, _ = run_search(ctx, query="outdoor", category="audio")
    assert found["applied"]["category"] == "speakers"


def test_a_named_product_is_never_missing_for_its_storage_size() -> None:
    pages = [{"sku": "NB-PH-007", "specs": [["Storage", "", "256GB / 512GB", ""]]}]
    products = fresh_catalog().catalog
    catalog = CatalogService(products, build_book("demo", pages, {"NB-PH-007"}))
    ctx = context(catalog, lexical(catalog))
    found, _ = run_search(ctx, query="Fairphone 5", storage_gb=512)
    assert found["products"][0]["id"] == "NB-PH-007" and "one price" in found["note"]
    other, _ = run_search(ctx, query="Fairphone 5", storage_gb=1024)
    assert other["products"][0]["id"] == "NB-PH-007" and "1024 GB is not" in other["note"]


def test_the_brand_of_the_device_named_is_not_the_brand_of_its_charger() -> None:
    catalog = fresh_catalog()
    ctx = context(catalog, lexical(catalog), message="a charger for my iPhone 15 Pro")
    found, _ = run_search(ctx, query="Apple iPhone 15 Pro", category="chargers")
    assert "brand" not in found["applied"] and found["products"]


def test_a_needs_ranking_is_traced_with_its_evidence() -> None:
    catalog = fresh_catalog()
    pages = [{"sku": "NB-PH-007", "specs": [["Camera", "", "50MP main", ""]]}]
    catalog = CatalogService(catalog.catalog, build_book("demo", pages, {"NB-PH-007"}))
    ctx = context(catalog, lexical(catalog))
    args = SearchProductsArgs(query="camera", category="smartphones")
    out = asyncio.run(search_products(args, ctx))
    assert out.trace is not None
    assert out.trace["ranked"][0]["id"] == "NB-PH-007"
    assert out.trace["ranked"][0]["why"] == ["Camera: 50MP main"]
    assert out.trace["considered"] == 10 and out.trace["without_evidence"] == 9
