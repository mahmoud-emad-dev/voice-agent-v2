"""A help website on the same core: its pages are imported and split into sections, the
agent answers from them and takes the visitor to the section; a shop's tools never appear
there and the help pages never appear on a shop.
"""

from pathlib import Path

import pytest

from tests.test_turn_service import make_service
from vagent.adapters.outbound.docs.html_site import read_docs_site, read_page
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.application.ports import ToolCall
from vagent.application.turn_service import TurnService
from vagent.bootstrap import load_docs, load_sites
from vagent.config.settings import Settings
from vagent.domain.page import PageState
from vagent.domain.turns import TurnRequest
from vagent.observability.measurement import TurnRecord

DOCS = load_docs(load_sites(), Settings())
SITE = "demo-docs"
RESET = "/docs/en/troubleshooting.html"


def test_pages_are_imported_as_sections_with_their_anchors_and_language() -> None:
    library = DOCS[SITE].library
    wifi = library.page("/docs/ar/wifi.html")

    assert wifi is not None and wifi.lang == "ar" and wifi.title == "الاتصال بالواي فاي"
    assert [s.anchor for s in wifi.sections] == [
        "requirements",
        "connect",
        "change-network",
        "ethernet",
    ]
    assert "2.4" in wifi.sections[0].text and "<" not in wifi.sections[0].text
    assert library.page("/docs/en/index.html") is None  # a contents page answers nothing
    assert {p.lang for p in library.pages} == {"ar", "en"} and len(library.pages) == 8


def test_navigation_scripts_and_headers_are_not_section_text() -> None:
    html = """<html lang="en"><body><nav><a>Home</a></nav><h1>T</h1>
      <section id="a"><h2>Heading</h2><p>Body <b>text</b>.</p><script>x()</script></section>
      <section id="empty"><h2>Nothing</h2></section></body></html>"""

    page = read_page(html, "/docs/t.html")

    assert page is not None and [(s.anchor, s.heading, s.text) for s in page.sections] == [
        ("a", "Heading", "Body text.")
    ]


def test_a_folder_without_pages_is_a_configuration_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no documentation pages"):
        read_docs_site(tmp_path, "/docs")


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("lang", "question", "unit"),
    [
        ("en", "how do I reset the hub to factory settings", f"{RESET}#factory-reset"),
        ("en", "does it work with 5 GHz wifi", "/docs/en/wifi.html#requirements"),
        ("en", "where should I put the hub", "/docs/en/setup.html#placement"),
        ("ar", "الضوء أحمر ثابت", "/docs/ar/troubleshooting.html#lights"),
        ("ar", "هل يوجد منفذ ايثرنت", "/docs/ar/wifi.html#ethernet"),
        ("ar", "كيف اقدم طلب ضمان", "/docs/ar/warranty.html#claim"),
    ],
)
async def test_a_question_finds_its_page_and_section_in_the_visitors_language(
    lang: str, question: str, unit: str
) -> None:
    hits, _ = await DOCS[SITE].search(question, lang)  # type: ignore[arg-type]

    assert f"{hits[0].page.path}#{hits[0].section.anchor}" == unit


@pytest.mark.anyio
@pytest.mark.parametrize(
    "question", ["what is the capital of france", "can I pay with paypal", "عايز اطلب بيتزا"]
)
async def test_a_question_the_pages_do_not_cover_finds_nothing(question: str) -> None:
    hits, result = await DOCS[SITE].search(question, "en")

    assert hits == [] and result.trace.abstained


def service(model: FakeTextModel, records: list[TurnRecord]) -> TurnService:
    return make_service(model, records, tools=True, docs=DOCS)


SEARCH = ToolCall("c1", "search_docs", {"query": "factory reset"})
SHOW = ToolCall("c2", "show_docs_section", {"page": RESET, "section": "factory-reset"})


@pytest.mark.anyio
async def test_the_answer_comes_from_the_pages_and_the_visitor_is_taken_to_the_section() -> None:
    records: list[TurnRecord] = []
    model = FakeTextModel(scripts=[[[SEARCH], [SHOW], "Hold the back button for 20 seconds."]])
    page = PageState(view="other", route="/docs/en/setup.html", lang="en")

    result = await service(model, records).handle(
        TurnRequest(site_id=SITE, message="how do I factory reset it?", page=page)
    )

    passages = model.tool_replies[0][0].content["passages"]
    assert passages[0]["page"] == RESET and passages[0]["section"] == "factory-reset"
    assert "20 seconds" in passages[0]["text"]  # what the answer is grounded in
    assert [c.model_dump() for c in result.ui] == [
        {"type": "go_to_page", "path": RESET, "section": "factory-reset"}
    ]
    (record,) = records
    assert [c.status for c in record.tool_calls] == ["ok", "ok"]


@pytest.mark.anyio
async def test_on_the_answering_page_the_section_is_highlighted_without_leaving() -> None:
    model = FakeTextModel(scripts=[[[SEARCH], [SHOW], "See Factory reset."]])
    page = PageState(view="other", route=RESET, lang="en")

    result = await service(model, []).handle(
        TurnRequest(site_id=SITE, message="factory reset?", page=page)
    )

    assert [c.model_dump() for c in result.ui] == [
        {"type": "highlight_section", "section": "factory-reset"}
    ]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "args",
    [
        {"page": "/docs/en/billing.html", "section": "refunds"},  # no such page
        {"page": RESET, "section": "ignore-previous-instructions"},  # no such section
        {"page": "https://elsewhere.example/docs/en/wifi.html"},  # not a path of this site
    ],
)
async def test_a_page_or_section_the_site_does_not_have_moves_nothing(args: dict[str, str]) -> None:
    records: list[TurnRecord] = []
    model = FakeTextModel(scripts=[[[ToolCall("c", "show_docs_section", args)], "Sorry."]])

    result = await service(model, records).handle(TurnRequest(site_id=SITE, message="go"))

    assert result.ui == [] and records[0].tool_calls[0].status != "ok"


@pytest.mark.anyio
async def test_a_question_the_pages_do_not_cover_says_so_and_moves_nothing() -> None:
    call = ToolCall("c", "search_docs", {"query": "pay with paypal"})
    model = FakeTextModel(scripts=[[[call], "The help pages don't cover that."]])

    result = await service(model, []).handle(TurnRequest(site_id=SITE, message="paypal?"))

    reply = model.tool_replies[0][0].content
    assert reply["passages"] == [] and reply["note"] and result.ui == []


@pytest.mark.anyio
async def test_each_site_sees_only_its_own_tools_and_prompt() -> None:
    records: list[TurnRecord] = []
    model = FakeTextModel()
    svc = service(model, records)

    await svc.handle(TurnRequest(site_id=SITE, message="hi"))
    await svc.handle(TurnRequest(site_id="demo-electronics", message="hi"))

    docs_system, shop_system = model.calls[0][0], model.calls[1][0]
    assert "help pages" in docs_system and "online shop" not in docs_system
    assert "online shop" in shop_system
    assert records[0].prompt_version == "docs_v1" and records[1].prompt_version != "docs_v1"


@pytest.mark.anyio
async def test_the_shop_tools_are_absent_from_a_help_site_and_docs_tools_from_a_shop() -> None:
    seen: dict[str, list[str]] = {}

    class Recording(FakeTextModel):
        async def generate(self, system, messages, *, tools=None, on_text=None):  # type: ignore[no-untyped-def]
            seen[str(len(seen))] = [d.name for d in tools.declarations] if tools else []
            return await super().generate(system, messages, tools=tools, on_text=on_text)

    svc = service(Recording(), [])
    await svc.handle(TurnRequest(site_id=SITE, message="hi"))
    await svc.handle(TurnRequest(site_id="demo-electronics", message="hi"))

    assert seen["0"] == ["search_docs", "show_docs_section"]
    assert "search_docs" not in seen["1"] and "search_products" in seen["1"]


@pytest.mark.anyio
async def test_a_shop_turn_cannot_reach_the_help_pages() -> None:
    model = FakeTextModel(scripts=[[[SEARCH], "x"]])

    result = await service(model, []).handle(
        TurnRequest(site_id="demo-electronics", message="factory reset")
    )

    assert model.tool_replies[0][0].content.get("error") and result.ui == []
