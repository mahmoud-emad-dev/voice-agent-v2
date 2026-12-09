"""The knowledge book: built by fixed rules, found exactly before broadly, one site only."""

import csv
import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_tools import CATALOG, VOCAB, call, session
from vagent import bootstrap
from vagent.application.knowledge_build import READERS, Draft, DraftPassage, build_book
from vagent.application.services.knowledge import MAX_CHARS, MAX_PER_DOC, KnowledgeService
from vagent.application.tools.knowledge import KNOWLEDGE_TOOLS
from vagent.application.tools.runner import ToolRunner
from vagent.application.tools.spec import ToolContext
from vagent.domain.catalog import Localized
from vagent.domain.knowledge import Evidence, KnowledgeBook, KnowledgeKind, KnowledgeSource
from vagent.knowledge import build, write

pytestmark = pytest.mark.anyio
PHONE, WATCH, OTHER = "NB-PH-001", "NB-SW-001", "NB-PH-002"
NAMES = {i: Localized(en=f"Model {i}", ar=f"موديل {i}") for i in (PHONE, WATCH, OTHER, "GONE-1")}
NOW = "2026-12-07T00:00:00+00:00"


def draft(
    doc_id: str,
    en: str,
    ar: str = "نص عربي",
    ids: list[str] | None = None,
    kind: KnowledgeKind = "guide",
    evidence: Evidence = "shop_advice",
) -> Draft:
    source = KnowledgeSource(title="Lab", url="https://lab.example/t", date="2026-11-01")
    return Draft(
        doc_id=doc_id,
        kind=kind,
        title=Localized(en="Title", ar="عنوان"),
        passages=[DraftPassage(Localized(en=en, ar=ar), evidence, sources=[source])],
        source_file="notes.json",
        product_ids=ids or [],
    )


def book(*drafts: Draft, previous: KnowledgeBook | None = None) -> KnowledgeBook:
    return build_book("demo-electronics", drafts, NAMES, built_at=NOW, previous=previous)[0]


def tool(built: KnowledgeBook | None, lang: Any = "en") -> Any:
    ctx = ToolContext(
        site_id="demo-electronics",
        session=session(),
        lang=lang,
        catalog=CATALOG,
        knowledge=KnowledgeService(built) if built else None,
    )
    return ToolRunner(KNOWLEDGE_TOOLS, max_rounds=3).for_turn(ctx, VOCAB)


# ---- building --------------------------------------------------------------------------


def test_amounts_of_money_are_left_out_and_reported() -> None:
    text = "It folds flat. It is SAR 50 cheaper. It lasts 30 hours."
    built, report = build_book(
        "s", [draft("a", text, "تُطوى. أرخص بـ 50 ريال. تدوم 30 ساعة.")], NAMES, built_at=NOW
    )
    passage = built.docs[0].passages[0]
    assert passage.text.en == "It folds flat. It lasts 30 hours."
    assert passage.text.ar == "تُطوى. تدوم 30 ساعة."
    assert report.prices_removed == {"a": 2}


def test_a_cheaper_claim_without_an_amount_is_marked_for_a_live_check() -> None:
    built = book(draft("a", "The older model costs less.", "الموديل الأقدم أرخص."))
    assert built.docs[0].passages[0].relative_price


def test_a_product_the_shop_does_not_list_gets_no_document() -> None:
    built, report = build_book(
        "s", [draft("a", "Text.", ids=["NOPE"]), draft("b", "Text.")], NAMES, built_at=NOW
    )
    assert [d.doc_id for d in built.docs] == ["b"]
    assert "NOPE" in report.skipped["a"]


def test_a_rebuild_keeps_versions_and_drops_what_is_gone() -> None:
    first = book(draft("same", "One."), draft("edited", "Old."), draft("deleted", "Bye."))
    second, report = build_book(
        "demo-electronics",
        [draft("same", "One."), draft("edited", "New."), draft("fresh", "Hi.")],
        NAMES,
        built_at="2026-12-08T00:00:00+00:00",
        previous=first,
    )
    assert {d.doc_id: d.version for d in second.docs} == {"same": 1, "edited": 2, "fresh": 1}
    assert (report.added, report.changed, report.removed, report.unchanged) == (
        ["fresh"], ["edited"], ["deleted"], 1,
    )  # fmt: skip
    assert first.revision != second.revision
    assert book(draft("same", "One.")).revision == book(draft("same", "One.")).revision


def test_a_book_of_another_site_is_never_extended() -> None:
    with pytest.raises(ValueError, match="belongs to demo-electronics"):
        build_book("other", [], NAMES, built_at=NOW, previous=book(draft("a", "Text.")))


@pytest.fixture
def sources(tmp_path: Path) -> Path:
    """One storefront article whose table disagrees with the phone's own page on battery."""
    article = {
        "slug": "phone-vs-other",
        "skus": [PHONE, OTHER],
        "title": ["Is it worth SAR 300?", "هل يستحق 300 ريال؟"],
        "dek": ["Two phones", "جوالان"],
        "updated": "2026-12-05",
        "verdict": ["The first suits travel.", "الأول للسفر."],
        "pick": [{"sku": PHONE, "if": [["you travel", "تسافر"]]}],
        "specs": [
            ["Battery", "البطارية", "4000 mAh", "4500 mAh", "4000", "4500"],
            ["Weight", "الوزن", "0.19 kg", "200 g", "190 جم", "200 جم"],
            ["KITRA price", "السعر", "SAR 1,799", "SAR 1,299", "1799 ريال", "1299 ريال"],
        ],
        "sections": [{"h": ["Feel", "الإحساس"], "p": [["Light in the hand.", "خفيف باليد."]]}],
        "sources": [{"title": "Lab", "url": "https://lab.example/t"}],
    }
    (tmp_path / "vs").mkdir()
    (tmp_path / "vs" / "phone-vs-other.json").write_text(json.dumps(article))
    (tmp_path / "p").mkdir()
    page = {"specs": [["Battery", "", "5000 mAh"], ["Weight", "", "190 g"]]}  # 190 g = 0.19 kg
    (tmp_path / "p" / f"{PHONE}.json").write_text(json.dumps(page))
    with (tmp_path / "products.csv").open("w", newline="") as f:
        rows = csv.writer(f)
        rows.writerow(["sku", "name_en", "name_ar"])
        rows.writerows([PHONE, "First Phone", "الجوال الأول"] if i == 0 else
                       [OTHER, "Second Phone", ""] for i in range(2))  # fmt: skip
    config = tmp_path / "sources.toml"
    config.write_text(
        'site = "demo-electronics"\nproducts = "products.csv"\nproduct_pages = "p"\n'
        'output = "knowledge.json"\n[[source]]\nformat = "articles"\npath = "vs"\n'
    )
    return config


def test_the_product_page_wins_over_an_article_table(sources: Path) -> None:
    built, report, _ = build(sources)
    table = next(p for p in built.docs[0].passages if p.evidence == "manufacturer_spec")
    assert table.text.en == "Weight: First Phone = 0.19 kg; Second Phone = 200 g"
    assert "ريال" not in table.text.ar and "البطارية" not in table.text.ar
    assert report.conflicts[0]["product_page"] == "5000 mAh"
    assert built.docs[0].title.en == "First Phone / Second Phone"  # its title stated a price


def test_a_paragraph_two_articles_share_is_kept_once(sources: Path) -> None:
    folder = sources.parent / "vs"
    copy = json.loads((folder / "phone-vs-other.json").read_text()) | {"slug": "second"}
    (folder / "second.json").write_text(json.dumps(copy))
    built, report, _ = build(sources)
    texts = [p.text.en for d in built.docs for p in d.passages]
    assert texts.count("Light in the hand.") == 1 and report.repeated == 1


def test_a_quoted_video_summary_is_left_to_its_own_document(sources: Path) -> None:
    summary = ["A reviewer prefers it at night.", "مراجع يفضله ليلًا."]
    article = sources.parent / "vs" / "phone-vs-other.json"
    text = json.loads(article.read_text())
    credit = ["Channel (2026). From its description.", "القناة (2026). من الوصف."]
    text["sections"].append({"h": ["The video", "الفيديو"], "p": [summary, credit]})
    article.write_text(json.dumps(text))
    (sources.parent / "videos.json").write_text(json.dumps([{"summary": summary}]))
    [draft] = READERS["articles"](article.parent, {"videos": "videos.json"})
    said = [p.text.en for p in draft.passages]
    assert "Light in the hand." in said and draft.repeated == 2
    assert not any(line[0] in t for line in (summary, credit) for t in said)


def test_a_new_book_is_swapped_in_and_the_old_one_kept(sources: Path) -> None:
    built, _, output = build(sources)
    write(built, output)
    article = sources.parent / "vs" / "phone-vs-other.json"
    article.write_text(article.read_text().replace("Light in the hand", "Heavy in the hand"))
    again, report, _ = build(sources)
    write(again, output)
    assert report.changed == ["article:phone-vs-other"]
    assert KnowledgeBook.model_validate_json(output.read_text()).revision == again.revision
    assert output.with_name(f"knowledge.{built.revision}.json").exists()
    assert not list(output.parent.glob("*.new"))


def test_what_the_assistant_should_ask_is_not_advice_to_the_visitor(tmp_path: Path) -> None:
    record = {
        "id": "q1", "kind": "guide", "intent": "study", "question": {"en": "L", "ar": "ل"},
        "answer": {"en": "Ask the major first. 16 GB lasts.", "ar": "اسأل عن التخصص. رام 16 تكفي."},
        "evidence": [{"type": "general_expertise", "title": "G"}], "product_ids": [],
    }  # fmt: skip
    (tmp_path / "q.jsonl").write_text(json.dumps(record))
    [found] = READERS["questions"](tmp_path / "q.jsonl", {})
    assert found.passages[0].text.en == "[Ask the visitor: Ask the major first.] 16 GB lasts."
    assert found.passages[0].text.ar == "[سؤال للزبون: اسأل عن التخصص.] رام 16 تكفي."


# ---- finding ---------------------------------------------------------------------------


def test_named_products_bring_the_document_about_both_first() -> None:
    service = KnowledgeService(
        book(
            draft("one", "Battery battery battery life.", ids=[PHONE]),
            draft("pair", "The first is lighter.", ids=[PHONE, OTHER], kind="comparison"),
        )
    )
    hits = service.find("battery", product_ids=[PHONE, OTHER]).hits
    assert [h.doc.doc_id for h in hits] == ["pair", "one"]


def test_nothing_on_a_named_product_is_said_not_filled_with_another() -> None:
    found = KnowledgeService(book(draft("a", "Great battery life.", ids=[PHONE]))).find(
        "battery life", product_ids=[WATCH]
    )
    assert found.hits == [] and found.reason == "nothing_on_these_products"


def test_an_unrelated_question_finds_nothing() -> None:
    service = KnowledgeService(book(draft("a", "Which charger wattage a laptop needs.")))
    assert service.find("weather tomorrow in the mountains near a laptop").hits == []
    assert service.find("charger wattage for my laptop").hits


def test_a_product_no_longer_listed_is_not_offered() -> None:
    service = KnowledgeService(book(draft("a", "Great battery life.", ids=["GONE-1"])))
    assert service.find("battery life").hits
    assert service.find("battery life", catalog=CATALOG).hits == []


def test_a_comparison_with_one_product_gone_is_not_offered() -> None:
    service = KnowledgeService(book(draft("a", "Great battery life.", ids=[PHONE, "GONE-1"])))
    assert service.find("battery life", catalog=CATALOG).hits == []


def test_a_passage_far_below_the_best_one_is_left_out() -> None:
    service = KnowledgeService(
        book(
            draft("glasses", "Comfortable headphones for glasses wearers have deep pads."),
            draft("camera", "A comfortable grip for wearers of gloves, and many other things."),
            *(draft(f"n{i}", f"Comfortable wearers note {i}.") for i in range(6)),
        )
    )
    hits = service.find("comfortable headphones for glasses wearers").hits
    assert [h.doc.doc_id for h in hits] == ["glasses"]


def test_an_answer_is_bounded() -> None:
    long = Draft(
        "long", "guide", Localized(en="Battery", ar="بطارية"),
        [DraftPassage(Localized(en="battery " * 190, ar="بطارية"), "shop_advice")] * 5, "f",
    )  # fmt: skip
    hits = KnowledgeService(book(long, draft("b", "battery " * 190))).find("battery").hits
    assert sum(h.doc.doc_id == "long" for h in hits) == MAX_PER_DOC
    assert sum(len(h.passage.text.en) for h in hits) <= MAX_CHARS


# ---- the tool and the site -------------------------------------------------------------


async def test_the_model_reads_the_basis_the_source_and_the_visitors_language() -> None:
    tested = draft(
        "a", "Tested at 12 hours.", "قيست 12 ساعة.", [PHONE], "review", "independent_test"
    )
    tested.limitations = "One sample."
    built = book(tested)
    args = {"question": "battery hours", "product_ids": PHONE}
    [passage] = (await call(tool(built, "ar"), "get_knowledge", args))["passages"]
    assert passage["text"] == "قيست 12 ساعة." and passage["basis"] == "a reviewer's test"
    assert passage["source"] == "Lab" and passage["date"] == "2026-11-01"
    assert list(passage["about"]) == [PHONE] and passage["note"] == "Limits: One sample."


async def test_a_guides_products_are_not_given_as_what_it_describes() -> None:
    built = book(draft("a", "Deeper pads press less.", ids=[PHONE], kind="guide"))
    [passage] = (await call(tool(built), "get_knowledge", {"question": "pads press"}))["passages"]
    assert not passage.get("about") and list(passage["related_not_recommended"]) == [PHONE]


async def test_an_unknown_product_is_an_error_and_no_book_means_no_tool() -> None:
    built = book(draft("a", "Text."))
    wrong = await call(tool(built), "get_knowledge", {"question": "why", "product_ids": "X-9"})
    assert wrong["error"]
    available = {"catalog"}
    assert KNOWLEDGE_TOOLS.declarations(available, {}) == []  # type: ignore[arg-type]


def test_a_book_built_for_another_site_stops_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "knowledge.json").write_text(book(draft("a", "T.")).model_dump_json())
    monkeypatch.setattr(bootstrap, "FIXTURE_DIR", tmp_path)
    site = bootstrap.load_sites()["demo-electronics"].model_copy(update={"data": "shop"})
    assert bootstrap.load_knowledge({"demo-electronics": site})
    with pytest.raises(ValueError, match="is for demo-electronics"):
        bootstrap.load_knowledge({"other": site})
