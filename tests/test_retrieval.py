import asyncio
from functools import cache
from pathlib import Path

import pytest

from vagent.application.retrieval.documents import product_text
from vagent.application.retrieval.profile import RetrievalProfile
from vagent.application.retrieval.query import (
    ProductFilters,
    allowed,
    extract_filters,
    parse_query,
)
from vagent.application.retrieval.service import (
    RetrievalResult,
    policy_retriever,
    product_retriever,
)
from vagent.application.retrieval.text import NormalizationProfile
from vagent.application.services.catalog import CatalogService
from vagent.domain.catalog import Catalog, PolicyBook

FIXTURE = Path(__file__).parents[1] / "src" / "vagent" / "fixtures" / "demo-electronics"
PRODUCTS = RetrievalProfile(
    name="test", version="1", unit="product", template="full_v1", filter_extraction="rules"
)


@cache
def catalog() -> CatalogService:
    return CatalogService(Catalog.model_validate_json((FIXTURE / "catalog.json").read_text()))


def search(raw: str, filters: ProductFilters | None = None) -> RetrievalResult:
    return asyncio.run(product_retriever(catalog(), PRODUCTS).retrieve(raw, filters))


def ids(raw: str) -> list[str]:
    return [h.id for h in search(raw).hits]


def test_query_keeps_raw_normalized_and_identifier_forms() -> None:
    q = parse_query("عايز Samsung S23 Ultra ٥١٢ جيجا", NormalizationProfile())
    assert q.raw == "عايز Samsung S23 Ultra ٥١٢ جيجا" and q.semantic == q.raw
    assert {"s23", "512"} <= set(q.identifiers)
    assert "512 gb" in q.lexical and q.lang == "mixed"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("عايز Samsung 512 جيجا تحت 4000",
         {"brand": ["samsung"], "price_max": 4000.0, "options": {"storage": "512"}}),
        ("أبي جوال بأقل من ٢٠٠٠ ريال", {"category": ["smartphones"], "price_max": 2000.0}),
        ("headphones between 100 and 300",
         {"category": ["headphones", "earbuds"], "price_min": 100.0, "price_max": 300.0}),
        # A number with a unit is a size, not a price.
        ("درون وزنه أقل من 250 جرام", {"category": ["drones"]}),
        # For accessories the device and its brand say what it is for, not what is wanted.
        ("Nintendo Switch accessories under 80",
         {"category": ["gaming-accessories"], "price_max": 80.0}),
        ("جراب ايفون", {"category": ["cases-sleeves"]}),
        ("Samsung charger", {"category": ["chargers"]}),
        # "for" alone marks an accessory only when a device or brand follows it.
        ("laptop for study", {"category": ["laptops"]}),
        ("something for my laptop", {}),
        # The store files a console's cases and docks under gaming accessories.
        ("جراب نينتندو سويتش", {"category": ["gaming-accessories"]}),
        # A brand that makes the accessory is the one wanted.
        ("شاحن انكر", {"brand": ["anker"], "category": ["chargers"]}),
        ("Sony controller", {"brand": ["sony"], "category": ["controllers"]}),
        # A product line names its brand; a bare model word does not.
        ("Galaxy Watch", {"brand": ["samsung"], "category": ["smartwatches"]}),
        ("Quest 2 بـ 256 جيجا", {"brand": ["meta"], "options": {"storage": "256"}}),
        ("Pro Max", {}),
        ("Hue dimmer switch", {"brand": ["philips-hue"]}),  # a light switch, not a Nintendo
        # Storage: Gulf "قيقا", or the word for capacity without a unit; a battery's is not.
        ("ابغى ايباد 512 قيقا",
         {"brand": ["apple"], "category": ["tablets"], "options": {"storage": "512"}}),
        ("هاتف سامسونج بسعة 512",
         {"brand": ["samsung"], "category": ["smartphones"], "options": {"storage": "512"}}),
        ("power bank بسعة 20000", {"category": ["power-banks"]}),
        # A word several categories share counts only when nothing more specific is named.
        ("سماعة رأس سوني", {"brand": ["sony"], "category": ["headphones"]}),
        ("سماعات بلوتوث في الأذن", {"category": ["earbuds"]}),
        ("سماعات بلوتوث", {"category": ["headphones", "earbuds", "speakers"]}),
        ("speaker from 300 to 500",
         {"category": ["speakers"], "price_min": 300.0, "price_max": 500.0}),
        ("battery from 8 to 10 hours", {"category": ["batteries"]}),
        ("من 1000 ل 2000", {"price_min": 1000.0, "price_max": 2000.0}),
        # "من" after a bound is not a range: high below low is read as the bound alone.
        ("اقل من 4000 و 2 سنه ضمان", {"price_max": 4000.0}),
        ("between 500 and 300", {}),
        ("Xiaomi phone", {"category": ["smartphones"], "unsold_brand": "Xiaomi"}),
        ("عندكم تلاجات؟", {"unsold_category": "تلاجات"}),
        ("RTX graphics card", {"unsold_brand": "RTX", "unsold_category": "graphics card"}),
        # A sold category wins: a phone case is not a "case" the shop lacks, a stand is sold.
        ("laptop stand for my printer", {"category": ["stands-mounts"]}),
        ("black wireless mouse", {"category": ["keyboards-mice"], "color": "black"}),
    ],
)  # fmt: skip
def test_rules_extract_only_unambiguous_constraints(text: str, expected: dict[str, object]) -> None:
    assert extract_filters(text, catalog()).as_dict() == expected


def test_product_lines_are_not_indexed_text() -> None:
    # Lines only read filters: indexed text keys the vector cache, so adding a line must not
    # change any product's text (or re-embed it).
    watch = catalog().get("NB-SW-002")  # Apple Watch Series 7
    assert "ايفون" in next(b for b in catalog().catalog.brands if b.slug == "apple").lines
    assert "ايفون" not in product_text(watch, catalog(), "full_v1")


def test_price_and_storage_are_checked_on_the_same_variant() -> None:
    s23 = catalog().get("NB-PH-001")  # 256 GB 4699, 512 GB 5199
    assert allowed(s23, ProductFilters(storage="512", max_price=5200), catalog())
    assert not allowed(s23, ProductFilters(storage="512", max_price=5000), catalog())
    assert allowed(s23, ProductFilters(max_price=5000), catalog())
    # A shop's catalog spells its sizes as option slugs ("512-gb"): same size, same answer.
    shop = s23.model_copy(
        update={
            "variants": [
                v.model_copy(
                    update={"options": {**v.options, "storage": v.options["storage"] + "-gb"}}
                )
                for v in s23.variants
            ]
        }
    )
    assert allowed(shop, ProductFilters(storage="512", max_price=5200), catalog())
    assert not allowed(shop, ProductFilters(storage="512", max_price=5000), catalog())


def test_filters_read_live_values_not_the_index() -> None:
    live = CatalogService(catalog().catalog)
    retriever = product_retriever(live, PRODUCTS)  # index built at the snapshot's prices
    cheap = ProductFilters(categories=("smartphones",), max_price=100)
    assert asyncio.run(retriever.retrieve("galaxy s23", cheap)).hits == []
    repriced = [
        p.model_copy(update={"variants": [], "price": 99.0}) if p.id == "NB-PH-001" else p
        for p in live.catalog.products
    ]
    live._catalog = live.catalog.model_copy(update={"products": repriced})  # a price drop
    hits = asyncio.run(retriever.retrieve("galaxy s23", cheap)).hits
    assert [h.id for h in hits] == ["NB-PH-001"]


def test_exact_ids_and_variant_skus_come_first() -> None:
    assert ids("NB-PH-004")[0] == "NB-PH-004"
    assert ids("sku nb-ph-001-lavender-512")[0] == "NB-PH-001"


def test_ladder_finds_names_spellings_and_filtered_requests() -> None:
    assert ids("Samsung Galaxy S23 Ultra")[0] == "NB-PH-001"
    assert ids("ايفون ١٥")[0] in {"NB-PH-008", "NB-PH-009"}  # noqa: RUF001
    assert ids("عايز Samsung 512 جيجا تحت 4000") == ["NB-PH-002"]


def test_a_brand_the_shop_does_not_sell_abstains_with_a_reason() -> None:
    result = search("Xiaomi phone")
    assert result.hits == [] and result.trace.abstained
    assert result.trace.abstain_reason == "the shop does not sell Xiaomi"
    fridges = search("عندكم ثلاجات؟")
    assert fridges.hits == [] and fridges.trace.abstain_reason == "the shop does not sell ثلاجات"


def test_trace_shows_every_stage() -> None:
    t = search("ابي باور بانك لونه ذهبي").trace
    assert t.filters == {"category": ["power-banks"], "color": "gold"}
    assert t.filter_source == "rules" and t.allowed is not None and t.allowed < 10
    assert t.lexical and t.selected == [i for i, _ in t.lexical][: len(t.selected)]
    assert t.corpus_version == catalog().catalog.version and t.profile == "test@1"
    assert {"normalize", "filters", "lexical", "total"} <= t.latency_ms.keys()


def test_policy_ladder_returns_sections_with_versions() -> None:
    book = PolicyBook.model_validate_json((FIXTURE / "policies.json").read_text())
    profile = RetrievalProfile(name="pol", version="1", unit="policy")
    result = asyncio.run(policy_retriever(book, profile).retrieve("cancel my order"))
    assert result.hits and result.hits[0].id in {"policy:orders#cancelling", "faq:faq-16"}
    assert all(d.version == book.effective for d in result.docs.values())


def test_profile_rejects_incoherent_ladders() -> None:
    with pytest.raises(ValueError, match=r"dense\.model"):
        RetrievalProfile(name="x", version="1", unit="product", dense={"enabled": True})
    with pytest.raises(ValueError, match="fusion needs both legs"):
        RetrievalProfile(name="x", version="1", unit="product", fusion={"method": "rrf"})
