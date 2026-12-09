"""Needs: products ordered by what is published about them, page by page, nothing invented."""

import re
from dataclasses import replace

import pytest

from tests.test_facts import CATALOG, page, service
from vagent.application.retrieval.text import normalize
from vagent.application.services.catalog import CatalogError, CatalogService, ProductQuery
from vagent.application.services.discovery import Discovery, discover, read_request
from vagent.application.services.needs import NEEDS, for_someone_else, needs_in, refused_in
from vagent.domain.catalog import Localized

pytestmark = pytest.mark.anyio
ALL_PHONES = ProductQuery(category="phones", limit=99)
PHONES = [p.id for p in CatalogService(CATALOG).search(ALL_PHONES).products]


async def find(catalog: CatalogService, message: str = "", **query: object) -> Discovery:
    request = ProductQuery(**{"category": "phones", "limit": 3, **query})  # type: ignore[arg-type]
    return await discover(request, catalog, None, message=message)


@pytest.mark.parametrize(
    ("said", "needs"),
    [
        ("أبي جوال تصويره ممتاز", ["camera"]),
        ("سماعة للسفر وبطارية تصمد", ["battery", "travel"]),
        ("something for the gym", ["sport"]),
        ("عطر خشبي", ["woody"]),
        ("عطر ورد ناعم للبنات", ["for_women", "rose"]),
        ("وريني صور الجوال", []),
        ("a lightning cable", []),
        ("a light grey phone", []),
        ("ابي شي للدراسة", ["study"]),
        ("a chair for the office", ["work"]),
        ("earbuds that block office noise", ["noise_cancelling"]),
        ("افضل جوال عندكم", ["top_model"]),
        ("best phone for photos", ["camera"]),
        ("the best price", []),
        ("جوال رخيص", ["low_price"]),
    ],
)
def test_needs_are_read_from_either_language(said: str, needs: list[str]) -> None:
    assert [n.name for n in needs_in(said)] == needs


async def test_stated_facts_decide_the_order_and_unknown_is_reported_not_ranked() -> None:
    last, middle = PHONES[-1], PHONES[-2]
    catalog = service(
        page(middle, ("Camera", "200MP main")),
        page(last, ("Camera", "50MP main, 12MP ultra wide, 5x telephoto")),
    )
    found = await find(catalog, query="camera")
    assert [p.id for p in found.products[:2]] == [last, middle]  # lenses, not megapixels
    assert (found.total, found.listing_total) == (2, len(PHONES))
    fit = found.fit(last)
    assert fit and fit.reasons == ("Camera: 50MP main, 12MP ultra wide, 5x telephoto",)
    assert found.fit(found.products[2].id) is None and "unknown, not no" in (found.note or "")


async def test_a_need_said_to_the_agent_counts_when_the_search_leaves_it_out() -> None:
    catalog = service(page(PHONES[-1], ("Camera", "50MP main")))
    assert (await find(catalog, "أبي جوال تصويره ممتاز")).products[0].id == PHONES[-1]
    assert (await find(catalog, "أبي جوال تصويره ممتاز", sort="price_asc")).needs is None


async def test_a_stated_no_is_not_evidence() -> None:
    catalog = service(page(PHONES[0], ("ANC", "No")), page(PHONES[1], ("ANC", "Yes")))
    found = await find(catalog, query="noise cancelling")
    assert found.needs and [f.product.id for f in found.needs.fits] == [PHONES[1]]


async def test_the_shops_own_words_count_unless_they_deny_the_need() -> None:
    def told(pid: str, text: str) -> CatalogService:
        products = [
            p.model_copy(update={"description": p.description.model_copy(update={"en": text})})
            if p.id == pid
            else p
            for p in CATALOG.products
        ]
        return CatalogService(CATALOG.model_copy(update={"products": products}))

    found = await find(told(PHONES[-1], "Tough. Made for running and the gym."), query="sport")
    assert found.products[0].id == PHONES[-1]
    fit = found.fit(PHONES[-1])
    assert fit and "Made for running and the gym." in fit.reasons[-1]
    denied = await find(told(PHONES[-1], "It is not made for the gym."), query="sport")
    assert denied.fit(PHONES[-1]) is None


async def test_more_goes_on_where_the_last_page_ended_and_ends() -> None:
    catalog = service(page(PHONES[-1], ("Camera", "50MP main")))
    request = ProductQuery(query="camera", category="phones", limit=4)
    seen: list[str] = []
    cursor = None
    while True:
        found = await discover(request, catalog, None, cursor=cursor)
        seen += [p.id for p in found.products]
        if (cursor := found.next_cursor) is None:
            break
    assert sorted(seen) == sorted(PHONES)  # each once
    with pytest.raises(CatalogError, match="search again"):
        await discover(request, catalog, None, cursor="another-version:4")


async def test_nothing_is_ordered_by_ratings_nobody_gave() -> None:
    rated = await find(CatalogService(CATALOG), sort="rating")
    assert rated.query.sort == "rating"
    bare = [p.model_copy(update={"rating": 0.0, "rating_count": 0}) for p in CATALOG.products]
    unrated = CatalogService(CATALOG.model_copy(update={"products": bare}))
    found = await find(unrated, sort="rating")
    assert found.query.sort != "rating" and found.products
    assert "no product here has a customer rating" in (found.note or "")


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("ابي عطر ما يكون ورد", []),
        ("ما ابي ورد ابي عود", ["oud"]),
        ("ما يهمني التصوير", []),
        ("I don't care about the camera", []),
        ("بدون عزل ضوضاء", []),
        ("headphones with no noise cancelling", []),
        ("not too expensive but with a good camera", ["camera"]),
        ("ما هو افضل جوال للتصوير", ["camera"]),
        ("ما افضل سماعة للسفر", ["travel"]),
        ("أبي جوال ويوصل للرياض", []),
        ("توصلون الرياض؟ أبي سماعة", []),
        ("سماعة للرياضة", ["sport"]),
        ("سماعة رياضية", ["sport"]),
        ("أبي جوال تصويره ممتاز", ["camera"]),
    ],
)
def test_only_a_need_the_visitor_wants_is_ranked_for(text: str, names: list[str]) -> None:
    assert [n.name for n in needs_in(text)] == names


def test_a_refused_need_is_told_apart_from_one_nobody_mentioned() -> None:
    assert refused_in("ابي عطر ما يكون ورد") == {"rose"}
    assert refused_in("ابي عطر ورد") == refused_in("ابي عطر") == frozenset()


async def test_a_need_they_turned_down_never_decides_the_order() -> None:
    catalog = service(page(PHONES[-1], ("Camera", "50MP main, 5x telephoto")))
    # The model searched the very word the visitor refused.
    found = await find(catalog, "أبي جوال ما يهمني التصوير", query="camera")
    assert found.needs is None
    assert (await find(catalog, "أبي جوال للتصوير", query="camera")).needs is not None


async def test_a_product_the_visitor_named_leads_a_search_for_its_brand_only() -> None:
    catalog = CatalogService(CATALOG)
    request = ProductQuery(query="Samsung", brand="samsung", limit=3)
    for said in (
        "عندك Galaxy S22 Ultra؟",
        "عندكم من سامسونج Galaxy S22 Ultra",
        "I'd like the Galaxy S22 Ultra",
        "I would like the Galaxy S22 Ultra",
    ):
        listed = await discover(request, catalog, None, message=said)
        assert listed.products[0].id == "NB-PH-002" and "named" in (listed.note or "")
    for said in (
        "cheaper than the Galaxy S22 Ultra",
        "ما أبي Galaxy S22 Ultra",
        "أرخص من Galaxy S22 Ultra",
        "أبي أرخص شوي من Galaxy S22 Ultra",
        "something like the Galaxy S22 Ultra",
    ):
        past = await discover(request, catalog, None, message=said)
        assert "named" not in (past.note or "")


def test_an_accent_does_not_hide_a_product() -> None:
    assert normalize("Véla Eau Fraîche") == "vela eau fraiche"
    assert normalize("آفاق إبداع مُؤثّر") == "افاق ابداع موثر"


async def test_a_need_beside_one_kind_ranks_that_kind_when_no_category_is_given() -> None:
    catalog = service(page(PHONES[-1], ("Camera", "50MP main, 12MP ultra wide, 5x telephoto")))
    found = await find(catalog, category=None, query="phone with a good camera")
    assert found.products[0].id == PHONES[-1] and {p.id for p in found.products} <= set(PHONES)
    unclear = await find(catalog, category=None, query="something with a good camera")
    assert unclear.needs is None


async def test_a_product_that_meets_both_needs_comes_before_one_strong_in_one() -> None:
    one, both = PHONES[0], PHONES[-1]
    catalog = service(
        page(one, ("Fragrance family", "Amber"), ("Base notes", "Amber, Musk")),
        page(both, ("Top notes", "Sandalwood"), ("Base notes", "Amber")),
    )
    found = await find(catalog, query="sandalwood and amber")
    assert [p.id for p in found.products[:2]] == [both, one]


async def test_a_scent_they_turned_down_is_left_out_and_silence_is_not_a_no() -> None:
    oud, clean = PHONES[0], PHONES[1]
    catalog = service(
        page(oud, ("Base notes", "Oud, Musk")), page(clean, ("Base notes", "Vanilla"))
    )
    found = await find(catalog, message="ابي عطر ما يكون فيه عود", query="عطر بدون عود", limit=99)
    ids = [p.id for p in found.products]
    assert ids[0] == clean and oud not in ids and len(ids) == len(PHONES) - 1
    assert "unknown" in (found.note or "")


def test_quiet_speaks_for_noise_cancelling_as_noise_does_but_not_a_quiet_room() -> None:
    need = next(n for n in NEEDS if n.name == "noise_cancelling")
    speaks = [
        bool(re.search(need.suits or "", said, re.I))
        for said in (
            "Commuters switching between noise cancellation and station announcements.",
            "Commuters and flyers who want quiet and long listening sessions.",
            "Home listeners with a quiet room and a headphone amplifier.",
        )
    ]
    assert speaks == [True, True, False]


async def test_a_tablet_with_a_pen_is_a_search_for_tablets() -> None:
    request = ProductQuery(category="phones-tablets", query="drawing")
    catalog = CatalogService(CATALOG)
    for said in ("a tablet with a phone holder", "تابلت مع حامل جوال"):
        assert read_request(request, said, catalog).category == "tablets"


def test_a_set_said_to_be_for_men_is_not_offered_for_a_mother_unless_the_page_says_both() -> None:
    men, women, both, silent = CATALOG.products[:4]
    named = [
        men.model_copy(update={"name": Localized(en="Men\u2019s care set", ar="طقم عناية")}),
        women.model_copy(update={"name": Localized(en="Women's gift set", ar="طقم نسائي")}),
        both.model_copy(update={"name": Localized(en="Set for men and women", ar="طقم")}),
        silent.model_copy(update={"name": Localized(en="Gift set", ar="طقم هدية")}),
    ]
    catalog = CatalogService(CATALOG.model_copy(update={"products": named}))
    assert for_someone_else("طقم هدية للوالدة", named, catalog) == {men.id}
    assert for_someone_else("a set for my husband", named, catalog) == {women.id}
    assert for_someone_else("a gift set", named, catalog) == set()


def test_a_drawing_need_is_not_read_from_fees() -> None:
    assert [n.name for n in needs_in("تابلت للرسم")] == ["drawing"]
    assert needs_in("كم رسوم التوصيل") == ()


async def test_the_best_is_a_top_model_in_the_shops_order_and_cheap_is_the_low_priced() -> None:
    first, second = PHONES[2], PHONES[5]
    catalog = service(
        page(first, ("Chip", "Snapdragon 8 Elite")), page(second, ("Chip", "A20 Pro"))
    )
    best = await find(catalog, query="best")
    assert [p.id for p in best.products[:2]] == [first, second] and best.total == 2
    cheap = [p.price for p in (await find(catalog, query="رخيص")).products]
    everything = sorted(p.price for p in CATALOG.products if p.id in PHONES)
    assert cheap == everything[:3]


async def test_between_equal_lenses_the_makers_top_phone_leads() -> None:
    lenses = ("Camera", "50MP main, 12MP ultra wide, 5x telephoto")
    middle, top = PHONES[0], PHONES[-1]
    catalog = service(page(middle, lenses), page(top, lenses, ("Chip", "Snapdragon 8 Elite")))
    assert [p.id for p in (await find(catalog, query="camera")).products[:2]] == [top, middle]


async def test_a_scent_they_turned_down_is_left_out_beside_a_need_they_have() -> None:
    oud, clean = PHONES[0], PHONES[1]
    catalog = service(
        page(oud, ("Base notes", "Oud, Vanilla")), page(clean, ("Base notes", "Vanilla"))
    )
    found = await find(catalog, message="ابي عطر فانيلا بدون عود", query="فانيلا", limit=99)
    assert found.products[0].id == clean and oud not in {p.id for p in found.products}


async def test_cheapest_first_for_a_use_keeps_the_use() -> None:
    catalog = service(
        *(page(p, ("Camera", "50MP main, 5x telephoto")) for p in (PHONES[2], PHONES[-1]))
    )
    found = await find(catalog, "رخيص للتصوير", query="camera", sort="price_asc")
    assert found.needs and {"camera", "low_price"} <= set(found.needs.needs)
    assert {p.id for p in found.products[:2]} == {PHONES[2], PHONES[-1]}


async def test_the_cheapest_of_a_scent_has_it_and_can_be_bought() -> None:
    """ "The cheapest oud perfume" was a sold-out one, then a product of another scent."""
    cheap, *others = CatalogService(CATALOG).search(replace(ALL_PHONES, sort="price_asc")).products
    names = {others[0].id: "Oud One", others[1].id: "Oud Two", others[2].id: "Oud Three"}
    products = tuple(
        p.model_copy(
            update={"name": Localized(en=names.get(p.id, p.name.en), ar=p.name.ar)}
            | ({"stock_status": "outofstock", "in_stock": False} if p.id == others[0].id else {})
        )
        for p in CATALOG.products
    )
    catalog = CatalogService(CATALOG.model_copy(update={"products": products}))
    found = await find(catalog, "how much is the cheapest oud phone?", sort="price_asc")
    assert [p.id for p in found.products] == [others[1].id, others[2].id, others[0].id]
    # The same when the search leaves the order out, and only for "the cheapest".
    for said in ("how much is the cheapest oud phone?", "كم أرخص جوال oud"):
        unsorted = await find(catalog, said)
        assert [p.id for p in unsorted.products] == [p.id for p in found.products]
        assert unsorted.query.sort == "price_asc"
    assert (await find(catalog, "an oud phone, not the cheapest")).query.sort != "price_asc"
    plain = await find(catalog, "the cheapest phone", sort="price_asc")
    assert plain.products[0].id == cheap.id
    assert others[0].id not in {p.id for p in plain.products}


async def test_a_brand_in_a_comparison_does_not_hide_the_other_maker() -> None:
    """ "Halden Aqua or Nimbus by Acme?" listed Acme's watches and never the Halden."""
    phones = CatalogService(CATALOG).search(ALL_PHONES).products
    ours = next(p for p in phones if p.brand == "samsung")
    other = next(p for p in phones if p.brand != "samsung")
    names = {ours.id: "Zephyr by Samsung", other.id: "Halden Aqua"}
    products = tuple(
        p.model_copy(update={"name": Localized(en=names[p.id], ar=names[p.id])})
        if p.id in names
        else p
        for p in CATALOG.products
    )
    catalog = CatalogService(CATALOG.model_copy(update={"products": products}))
    ask = ProductQuery(query="Halden Aqua Zephyr Samsung", limit=5)

    both = read_request(ask, "Halden Aqua or Zephyr by Samsung?", catalog)
    assert both.brand is None and both.query == "Halden Aqua Zephyr"
    one = read_request(replace(ask, query="Zephyr Samsung"), "Zephyr or not?", catalog)
    assert one.brand == "samsung"
    # Shared words are features, not a name: the brand asked for stays.
    feature = read_request(
        replace(ask, query="Samsung wireless earbuds"), "Samsung or LG?", catalog
    )
    assert feature.brand == "samsung"


def test_a_name_several_sections_share_means_all_of_them() -> None:
    """ "Acme" alone opened its women's shelf only."""
    kin = ["smartphones", "tablets"]
    shared = Localized(en="Zephyr", ar="زفير")
    categories = tuple(
        c.model_copy(update={"name": shared}) if c.slug in kin else c for c in CATALOG.categories
    )
    catalog = CatalogService(CATALOG.model_copy(update={"categories": categories}))
    found = read_request(ProductQuery(query="zephyr", limit=5), "", catalog)
    assert found.category and sorted(found.category.split(",")) == kin and not found.query


def test_the_brand_of_what_the_visitor_owns_is_no_filter() -> None:
    catalog = CatalogService(CATALOG)
    brand = catalog.get(PHONES[0]).brand
    asked = ProductQuery(category="smartphones")
    assert read_request(asked, f"show me {brand} phones", catalog).brand == brand
    assert read_request(asked, f"I have a {brand}, which one next?", catalog).brand is None
    hub = ProductQuery(category="chargers", query="fast apple")
    assert read_request(hub, "I have an iPhone, which charger?", catalog).brand is None
