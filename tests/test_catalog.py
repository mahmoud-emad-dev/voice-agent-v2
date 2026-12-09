from functools import cache
from pathlib import Path

import pytest

from scripts.build_fixture import build
from tests.test_tools import CATALOG
from vagent.application.catalog_sync import build_catalog
from vagent.application.ports import CatalogSnapshot
from vagent.application.retrieval.query import extract_filters
from vagent.application.services.catalog import (
    CatalogError,
    CatalogService,
    ProductQuery,
    normalize,
)
from vagent.bootstrap import load_sites
from vagent.domain.catalog import (
    BrandWords,
    Catalog,
    CategoryWords,
    Localized,
    ProductWords,
    Vocabulary,
)
from vagent.domain.commerce import SyncedCategory, SyncedProduct

FIXTURE = Path(__file__).parents[1] / "src" / "vagent" / "fixtures" / "demo-electronics"


@cache
def service() -> CatalogService:
    return CatalogService(Catalog.model_validate_json((FIXTURE / "catalog.json").read_text()))


def ids(query: ProductQuery) -> list[str]:
    return [p.id for p in service().search(query).products]


def test_fixture_is_a_realistic_store() -> None:
    catalog = service().catalog
    assert 150 <= len(catalog.products) <= 250
    assert len({p.id for p in catalog.products}) == len(catalog.products)
    assert len({p.category for p in catalog.products}) >= 20


def test_structured_search_filters_and_sorts() -> None:
    outcome = service().search(
        ProductQuery(category="smartphones", brand="Samsung", max_price=5000, sort="price_asc")
    )
    assert outcome.query.brand == "samsung"  # names resolve to the slug the page uses
    assert outcome.total == len(outcome.products) > 0
    prices = [p.price for p in outcome.products]
    assert prices == sorted(prices) and max(prices) <= 5000
    assert {p.brand for p in outcome.products} == {"samsung"}


def test_a_parent_category_includes_its_subcategories() -> None:
    outcome = service().search(ProductQuery(category="audio", limit=50))
    assert {"headphones", "earbuds", "speakers"} <= {p.category for p in outcome.products}


def test_default_order_is_the_store_featured_order() -> None:
    outcome = service().search(ProductQuery(category="smartphones", limit=10))
    ranks = [(-p.rank, -p.featured, -p.rating_count) for p in outcome.products]
    assert ranks == sorted(ranks) and outcome.query.sort == "featured"


def test_query_matches_names_in_both_languages() -> None:
    assert ids(ProductQuery(query="iphone 15 pro")) == ["NB-PH-009"]
    arabic = service().search(ProductQuery(query="جوال سامسونج", limit=20))
    # Brand names stay Latin in Arabic product names, so the brand word relaxes the match.
    assert arabic.total > 0


def test_colour_family_word_matches_named_colours() -> None:
    green = service().search(ProductQuery(color="green", limit=50))
    assert green.total > 0
    assert all(any("green" in c for c in p.colors) for p in green.products)


@pytest.mark.parametrize(
    ("query", "code"),
    [
        (ProductQuery(brand="Lenovo"), "unknown_brand"),
        (ProductQuery(category="fridges"), "unknown_category"),
        (ProductQuery(color="plaid"), "unknown_color"),
        (ProductQuery(min_price=500, max_price=100), "bad_price_range"),
    ],
)
def test_requests_the_catalog_cannot_answer_say_how_to_fix_them(
    query: ProductQuery, code: str
) -> None:
    with pytest.raises(CatalogError) as error:
        service().search(query)
    assert error.value.code == code and error.value.hint


def test_get_is_exact_and_rejects_unknown_ids() -> None:
    assert service().get("nb-ph-001").id == "NB-PH-001"
    with pytest.raises(CatalogError, match="unknown_product"):
        service().get("NB-XX-999")


PRODUCT = {
    "sku": "NB-T-1", "slug": "t", "name": {"en": "Galaxy T", "ar": "ت"}, "brand": "b",
    "category": "c", "regular_price": 100, "sale_price": None, "attributes": [],
    "color": "black", "variations": [], "stock_status": "instock", "stock_quantity": 3,
    "short_description": {"en": "", "ar": ""}, "description": {"en": "", "ar": ""},
    "features": [], "specs": [], "compatibility": [], "tags": ["value"],
    "rating": {"average": 4, "count": 1}, "showcase_rank": 0, "featured": False,
    "date_created": "2026-01-01", "warranty_months": 12, "shipping_class": "standard",
    "images": [], "source": "amazon-berkeley-objects", "source_key": "abo-x",
    "spec_source": {"abo": "X"},
}  # fmt: skip


def _export(*products: dict[str, object]) -> dict[str, object]:
    return {
        "store": "s", "schema_version": 2, "currency": "SAR", "prices_include_vat": True,
        "spec_labels": {}, "categories": [], "brands": [], "colors": [], "products": products,
    }  # fmt: skip


STORE = {"schema_version": 1, "policies": [], "faq": []}


def test_converter_keeps_ids_and_derives_price_bands() -> None:
    fixture, _ = build(
        _export(
            PRODUCT,
            {**PRODUCT, "sku": "NB-T-2", "regular_price": 50},
            {**PRODUCT, "sku": "NB-T-3", "regular_price": 900, "tags": []},
        ),
        STORE,
        "2026-10-10",
    )
    tags = {p["id"]: p["fixture_tags"] for p in fixture["products"]}
    assert tags == {"NB-T-1": ["budget"], "NB-T-2": ["budget"], "NB-T-3": ["premium"]}


def test_converter_records_provenance_aliases_and_a_content_version() -> None:
    fixture, _ = build(_export(PRODUCT), STORE, "2026-10-20")
    product = fixture["products"][0]
    assert product["provenance"]["source"] == "amazon-berkeley-objects"
    assert product["provenance"]["source_id"] == "abo-x"
    assert "جالكسي" in product["aliases"]  # from the model word "Galaxy" in the name
    # The version follows the product data, not the build date.
    assert build(_export(PRODUCT), STORE, "2026-10-25")[0]["version"] == fixture["version"]
    changed = build(_export({**PRODUCT, "regular_price": 101}), STORE, "2026-10-20")[0]
    assert changed["version"] != fixture["version"]


def test_every_fixture_product_names_its_source() -> None:
    for product in service().catalog.products:
        assert product.provenance.source in {"wikipedia", "amazon-berkeley-objects"}
        assert product.provenance.source_url and product.description.en


def test_arabic_digits_survive_normalization() -> None:
    # The diacritics range must stop before the Arabic-Indic digits (U+0660-0669).
    assert normalize("أقل من ٥٠٠ ريال") == "اقل من 500 ريال"  # noqa: RUF001
    assert normalize("مُمْتاز") == "ممتاز"


def test_brand_names_resolve_from_arabic_spellings() -> None:
    outcome = service().search(ProductQuery(brand="سامسونج", category="smartphones"))
    assert outcome.query.brand == "samsung" and outcome.total > 0


def test_fixture_knows_shoppers_words_for_categories_and_unsold_brands() -> None:
    categories = {c.slug: c for c in service().catalog.categories}
    assert "جوال" in categories["smartphones"].aliases
    assert "Lenovo" in service().catalog.other_brands


def test_a_synchronized_shops_default_listing_leads_with_its_featured_products() -> None:
    # "phones" led with Xiaomi. The sync's rank was an index in name
    # order, and the default listing put the highest first: reverse alphabetical.
    def phone(sku: str, name: str, featured: bool = False) -> SyncedProduct:
        return SyncedProduct(
            external_id=sku, sku=sku, slug=sku.lower(), name=name, kind="simple", active=True,
            categories=("smartphones",), brands=(), price=1000, regular_price=1000,
            stock_quantity=3, modified="2026-11-01T10:00:00", featured=featured,
        )  # fmt: skip

    snapshot = CatalogSnapshot(
        version=1,
        products=[
            phone("P-1", "Xiaomi Redmi 15"),
            phone("P-2", "Apple iPhone 17"),
            phone("P-3", "Samsung Galaxy S26 Ultra", featured=True),
        ],
        categories=[
            SyncedCategory(external_id="9", slug="smartphones", name="Smartphones", parent=None)
        ],
    )
    catalog = CatalogService(build_catalog(snapshot, load_sites()["demo-electronics"]))
    listing = catalog.search(ProductQuery(category="smartphones"))
    assert [p.id for p in listing.products] == ["P-3", "P-2", "P-1"]


def test_a_synchronized_catalog_takes_the_sites_vocabulary() -> None:
    """A shop's own names are English only; the site's vocabulary gives the Arabic names,
    the Arabic spellings of brands and what the shop does not sell."""
    record = SyncedProduct(
        external_id="1", sku="P-1", slug="p-1", name="Galaxy S24", kind="simple", active=True,
        categories=("smartphones",), brands=("samsung",), price=3000, regular_price=3000,
        stock_quantity=3, modified="2026-11-01T10:00:00",
    )  # fmt: skip
    snapshot = CatalogSnapshot(
        version=1,
        products=[record],
        categories=[
            SyncedCategory(external_id="9", slug="smartphones", name="Smartphones", parent=None)
        ],
    )
    words = Vocabulary(
        brands={"samsung": BrandWords(aliases=["سامسونج"])},
        categories={"smartphones": CategoryWords(ar="الجوالات", aliases=["جوال"])},
        other_brands=["Huawei", "هواوي"],
        products={
            "P-1": ProductWords(
                short=Localized(en="A phone for photos.", ar="جوال للتصوير."),
                description=Localized(en="It has three cameras.", ar="فيه ثلاث كاميرات."),
                must_know="no charger in the box",
            )
        },
    )
    site = load_sites()["demo-electronics"]

    plain = CatalogService(build_catalog(snapshot, site))
    worded = CatalogService(build_catalog(snapshot, site, words))

    assert plain.catalog.categories[0].name.ar == "Smartphones"
    assert worded.catalog.categories[0].name.ar == "الجوالات"
    assert worded.catalog.categories[0].aliases == ["جوال"]
    assert worded.catalog.brands[0].aliases == ["سامسونج"]
    assert worded.catalog.other_brands == ["Huawei", "هواوي"]
    assert plain.catalog.products[0].short.ar == ""
    assert worded.catalog.products[0].short.ar == "جوال للتصوير."
    assert worded.catalog.products[0].description.en == "It has three cameras."
    assert worded.catalog.products[0].must_know == "no charger in the box"


def test_a_synchronized_product_sits_in_its_subcategory_and_still_under_the_parent() -> None:
    """WooCommerce may list the parent first ("audio", "audio-headphones"): the product takes
    the most specific one, so both a subcategory and a parent filter find it."""
    record = SyncedProduct(
        external_id="1", sku="H-1", slug="h-1", name="WH-1000XM6", kind="simple", active=True,
        categories=("audio", "audio-headphones"), brands=("sony",), price=1500,
        regular_price=1500, stock_quantity=3, modified="2026-11-01T10:00:00",
    )  # fmt: skip
    snapshot = CatalogSnapshot(
        version=1,
        products=[record],
        categories=[
            SyncedCategory(external_id="1", slug="audio", name="Audio", parent=None),
            SyncedCategory(
                external_id="2", slug="audio-headphones", name="Headphones", parent="audio"
            ),
        ],
    )
    catalog = CatalogService(build_catalog(snapshot, load_sites()["demo-electronics"]))

    assert catalog.get("H-1").category == "audio-headphones"
    assert catalog.search(ProductQuery(category="audio-headphones")).total == 1
    assert catalog.search(ProductQuery(category="audio")).total == 1


def test_an_arabic_query_is_read_through_the_sites_vocabulary() -> None:
    """An English-only shop: the Arabic words for its brands and subcategories come from the
    vocabulary, and the visitor's Arabic then names a brand and a category filter."""
    record = SyncedProduct(
        external_id="1", sku="W-1", slug="w-1", name="Forerunner 970", kind="simple",
        active=True, categories=("wearables-watch",), brands=("garmin",), price=2500,
        regular_price=2500, stock_quantity=3, modified="2026-11-01T10:00:00",
    )  # fmt: skip
    snapshot = CatalogSnapshot(
        version=1,
        products=[record],
        categories=[
            SyncedCategory(external_id="1", slug="wearables", name="Wearables", parent=None),
            SyncedCategory(
                external_id="2", slug="wearables-watch", name="Watch", parent="wearables"
            ),
        ],
    )
    words = Vocabulary(
        brands={"garmin": BrandWords(aliases=["جارمن"])},
        categories={"wearables-watch": CategoryWords(ar="ساعة", aliases=["ساعات"])},
    )
    catalog = CatalogService(build_catalog(snapshot, load_sites()["demo-electronics"], words))

    found = extract_filters("ساعة جارمن للجري", catalog)

    assert found.brands == ("garmin",)
    assert found.categories == ("wearables-watch",)


@pytest.mark.parametrize("name", ["laptops", "Laptops", "laptop", "لابتوب", "LAPTOP"])
def test_a_category_is_found_by_its_names_not_only_its_slug(name: str) -> None:
    catalog = service()
    assert catalog.search(ProductQuery(category=name)).query.category == "laptops"


def test_an_unknown_category_is_still_refused() -> None:
    with pytest.raises(CatalogError, match="categories"):
        service().search(ProductQuery(category="washing machines"))


def test_a_name_without_its_brand_does_not_win_over_another_brand_the_visitor_named() -> None:
    """ "RingConn Gen 2" is "gen 2" without its brand: "Bose Ultra Gen 2" meant the Bose
    headphones, and the comparison showed the ring. Alone or with its own brand it still counts."""
    assert [p.id for p in CATALOG.named_in("galaxy s23 ultra")] == ["NB-PH-001"]
    assert [p.id for p in CATALOG.named_in("samsung galaxy s23 ultra")] == ["NB-PH-001"]
    assert CATALOG.named_in("apple galaxy s23 ultra") == []


def test_a_search_for_a_one_word_name_means_that_product() -> None:
    # "DualSense PlayStation" ranked PlayStation products above the DualSense.
    pad = CATALOG.get("NB-CT-001")
    renamed = pad.model_copy(update={"name": pad.name.model_copy(update={"en": "Sony DualSense"})})
    products = [renamed if p.id == pad.id else p for p in CATALOG.catalog.products]
    shop = CatalogService(CATALOG.catalog.model_copy(update={"products": products}))
    everything = {p.id for p in products}
    assert [p.id for p in shop.search_named("DualSense PlayStation", everything)] == [pad.id]
    # Only among what the search's filters allow, and never in a reply's names.
    assert shop.search_named("DualSense PlayStation", set()) == []
    assert shop.named_in("I like the DualSense") == []
    # A one-word name that is also a category word means the category, not one product.
    assert shop.search_named("controllers", everything) == []
