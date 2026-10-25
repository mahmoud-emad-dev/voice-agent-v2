from functools import cache
from pathlib import Path

import pytest

from vagent.application.retrieval.documents import (
    PRODUCT_TEMPLATES,
    ProductTemplate,
    policy_docs,
    product_docs,
    product_text,
)
from vagent.application.retrieval.lexical import BM25Index
from vagent.application.retrieval.text import NormalizationProfile, normalize, tokens
from vagent.application.services.catalog import CatalogService
from vagent.domain.catalog import Catalog, PolicyBook

FIXTURE = Path(__file__).parents[1] / "src" / "vagent" / "fixtures" / "demo-electronics"
AR = NormalizationProfile()


@cache
def catalog() -> CatalogService:
    return CatalogService(Catalog.model_validate_json((FIXTURE / "catalog.json").read_text()))


@cache
def index(template: ProductTemplate = "short_v1") -> BM25Index:
    return BM25Index(product_docs(catalog(), template), AR)


def top(query: str, template: ProductTemplate = "short_v1") -> str:
    return index(template).search(query, 1)[0].id


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("NB-PH-001", ["nb-ph-001", "nb", "ph", "001"]),
        ("S23 Ultra", ["s23", "23", "ultra"]),  # whole identifier first, then its parts
        ("٥١٢ جيجا", ["512", "gb"]),  # Arabic digits and unit words fold
        ("512GB", ["512gb", "512", "gb"]),
        ("WH-1000XM4", ["wh-1000xm4", "wh", "1000", "xm", "4"]),
        ("السماعات", ["سماعات"]),  # light prefix stem
        ("إضاءة ذكيّة", ["اضاءه", "ذكيه"]),  # alef, taa marbuta, shadda
    ],
)
def test_tokens_keep_identifiers_whole_and_fold_arabic(text: str, expected: list[str]) -> None:
    assert tokens(text, AR) == expected


def test_every_option_can_be_switched_off() -> None:
    raw = NormalizationProfile(
        name="raw",
        fold_letters=False,
        strip_diacritics=False,
        latin_digits=False,
        light_stem="none",
        fold_units=False,
    )
    assert tokens("الإضاءة ٥١٢ جيجا", raw) == ["الإضاءة", "٥١٢", "جيجا"]
    assert normalize("S23") == "s23"


@pytest.mark.parametrize("template", PRODUCT_TEMPLATES)
def test_no_template_indexes_live_facts(template: ProductTemplate) -> None:
    for product in catalog().catalog.products:
        text = product_text(product, catalog(), template)
        repriced = product.model_copy(
            update={"price": 1.5, "stock_status": "outofstock", "fixture_tags": ["budget"]}
        )
        assert product_text(repriced, catalog(), template) == text


def test_bm25_finds_exact_names_and_arabic_spellings() -> None:
    assert top("iphone 15 pro") == "NB-PH-009"
    assert top("سامسونج S23 الترا") == "NB-PH-001"  # brand and model aliases


def test_bm25_ranking_is_deterministic_and_respects_allowed() -> None:
    first = index().search("سماعات", 10)
    assert first == index().search("سماعات", 10)
    allowed = {first[3].id, first[5].id}
    assert [h.id for h in index().search("سماعات", 10, allowed)] == [first[3].id, first[5].id]
    assert index().search("كلمة_غير_موجودة", 10) == []


def test_bm25_parameters_change_the_ranking_inputs() -> None:
    docs = product_docs(catalog(), "short_v1")
    flat = BM25Index(docs, AR, k1=1.2, b=0.0).search("cable", 20)
    normed = BM25Index(docs, AR, k1=1.2, b=1.0).search("cable", 20)
    assert [h.score for h in flat] != [h.score for h in normed]


def test_policies_split_by_section_and_faq_with_provenance() -> None:
    book = PolicyBook.model_validate_json((FIXTURE / "policies.json").read_text())
    docs = policy_docs(book)
    assert len(docs) == sum(len(p.sections) for p in book.policies) + len(book.faq)
    shipping = next(d for d in docs if d.id == "policy:shipping#fees")
    assert shipping.title.startswith("Shipping and delivery > ")
    assert shipping.version == book.effective and shipping.source == book.source
    ranked = BM25Index(docs, AR).search("كم رسوم التوصيل", 3)
    assert ranked and ranked[0].id.startswith(("policy:shipping", "faq:"))
