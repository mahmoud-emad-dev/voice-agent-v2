"""Names as visitors say, spell or are heard to say them, resolved without substituting."""

import pytest

from vagent.application.catalog_sync import build_catalog
from vagent.application.ports import CatalogSnapshot
from vagent.application.services.catalog import CatalogService, ProductQuery
from vagent.bootstrap import load_sites
from vagent.domain.catalog import BrandWords, Vocabulary
from vagent.domain.commerce import SyncedCategory, SyncedProduct

NAMES = {
    "P-1": ("Sony WH-1000XM6", "sony", "headphones"),
    "P-2": ("Sony WF-1000XM6", "sony", "earbuds"),
    "P-3": ("Bose QuietComfort Ultra Headphones (2nd Gen)", "bose", "headphones"),
    "P-4": ("Apple iPhone 16", "apple", "phones"),
    "P-5": ("Apple iPhone 16 Pro", "apple", "phones"),
    "P-6": ("Samsung Galaxy S26 Ultra", "samsung", "phones"),
    "P-7": ("velora nocturne / عطر فيلورا نوكتيرن 100 مل", "niche", "perfumes"),
    "P-8": ("Velora perfume / عطر فيلورا 100 مل", "niche", "perfumes"),
}
WORDS = Vocabulary(
    brands={
        "sony": BrandWords(aliases=["سوني"]),
        "bose": BrandWords(aliases=["بوز"]),
        "apple": BrandWords(lines=["iphone", "ايفون"]),
        "samsung": BrandWords(lines=["galaxy", "جالكسي"]),
    },
    words={"qc": "quietcomfort"},
)


def shop(**filed: tuple[str, ...]) -> CatalogService:
    products = [
        SyncedProduct(
            external_id=pid, sku=pid, slug=pid.lower(), name=name, kind="simple", active=True,
            categories=filed.get(pid.replace("-", ""), (kind,)), brands=(brand,), price=100,
            regular_price=100, stock_quantity=1, modified="2026-11-01T10:00:00",
        )
        for pid, (name, brand, kind) in NAMES.items()
    ]  # fmt: skip
    slugs = [("audio", None), ("headphones", "audio"), ("earbuds", "audio"), ("phones", None),
             ("perfumes", None), ("gifts", None), ("tech-gifts", "gifts")]  # fmt: skip
    categories = [
        SyncedCategory(external_id=str(i), slug=s, name=s.title(), parent=parent)
        for i, (s, parent) in enumerate(slugs)
    ]
    snapshot = CatalogSnapshot(version=1, products=products, categories=categories)
    return CatalogService(build_catalog(snapshot, load_sites()["demo-electronics"], WORDS))


@pytest.mark.parametrize(
    ("said", "meant"),
    [
        ("Sony WH-1000XM6", ["P-1"]),
        ("سوني إكس إم ستة", ["P-1", "P-2"]),  # two products fit: ask, do not pick
        ("sony xm 6 headphones", ["P-1"]),
        ("بوز كيو سي ألترا الجيل الثاني", ["P-3"]),
        ("Bose QuietComfort Ultra Gen 2", ["P-3"]),
        ("آيفون ستة عشر", ["P-4"]),
        ("iphone 16 pro", ["P-5"]),
        ("جالكسي اس ستة وعشرين الترا", ["P-6"]),
        ("ضيف فيلورا نكتيرن للعربة", ["P-7"]),
        # Not another generation, and not a product at all.
        ("sony xm7", []),
        ("bose qc ultra first gen", []),
        ("galaxy s23 ultra", []),
        ("a phone under 2000", []),
        ("sony headphones", []),
    ],
)
def test_a_spoken_name_means_its_product_or_none(said: str, meant: list[str]) -> None:
    assert sorted(p.id for p in shop().spoken(said)) == meant


def test_a_product_is_listed_in_every_category_the_shop_files_it_under() -> None:
    catalog = shop(P4=("phones", "tech-gifts"))

    def ids(category: str) -> list[str]:
        return [p.id for p in catalog.search(ProductQuery(category=category)).products]

    assert ids("phones") == ["P-4", "P-5", "P-6"]
    assert ids("tech-gifts") == ids("gifts") == ["P-4"]  # and below the parent
    assert "gifts" in catalog.category_slugs()


def test_a_product_without_a_brand_can_still_be_shown() -> None:
    catalog = shop()
    bare = catalog.get("P-7").model_copy(update={"brand": ""})
    assert catalog.product_cue(bare).brand == "velora nocturne"


def test_a_spoken_model_of_a_line_sold_in_other_numbers_is_said_to_be_missing() -> None:
    catalog = shop()
    assert catalog.unsold_codes("سوني إكس إم تسعة") == ["xm9"]
    assert catalog.unsold_codes("ايفون اثنا عشر او iphone 12") == ["iphone 12"]
    assert catalog.unsold_codes("سوني إكس إم ستة") == []
    assert catalog.unsold_codes("iphone 16 under 4000") == []
    assert catalog.unsold_codes("sony with ip68") == []  # a spec, not a model


def test_the_alternatives_to_an_unsold_model_are_of_its_own_line() -> None:
    assert [p.id for p in shop().nearest_models("galaxy s23 ultra")] == ["P-6"]
    assert {p.id for p in shop().nearest_models("سوني إكس إم تسعة")} == {"P-1", "P-2"}
    assert shop().nearest_models("galaxy s26 ultra") == []
