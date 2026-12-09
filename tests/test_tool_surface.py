"""The compact tool surface: fewer tools for the model, the same handlers, checks and records."""

from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel

from tests.test_tools import CATALOG, POLICIES, VOCAB, session
from vagent.application.ports import ToolCall
from vagent.application.tools.comparison import COMPARISON_TOOLS
from vagent.application.tools.context import CONTEXT_TOOLS
from vagent.application.tools.memory import MEMORY_TOOLS
from vagent.application.tools.quick_view import QUICK_VIEW_TOOLS
from vagent.application.tools.runner import ToolRunner, TurnTools
from vagent.application.tools.shop import SHOP_TOOLS
from vagent.application.tools.spec import Skill, ToolContext, ToolOutput, ToolRegistry, ToolSpec
from vagent.application.tools.surface import CompactSurface, Facade
from vagent.domain.page import PageState

pytestmark = pytest.mark.anyio
FULL = SHOP_TOOLS + QUICK_VIEW_TOOLS + COMPARISON_TOOLS + MEMORY_TOOLS
SURFACE = CompactSurface()
PHONE = "NB-PH-001"


def compact(
    *, allowed: frozenset[str] | None = None, page: PageState | None = None, **ctx: Any
) -> TurnTools:
    context = ToolContext(
        site_id="demo-electronics",
        session=session().model_copy(update={"page": page}),
        lang="en",
        catalog=CATALOG,
        policies=POLICIES,
        **ctx,
    )
    runner = ToolRunner(FULL + CONTEXT_TOOLS, max_rounds=6, surface=SURFACE)
    return runner.for_turn(context, VOCAB, allowed)


async def call(tools: TurnTools, name: str, args: dict[str, Any]) -> dict[str, Any]:
    (reply,) = await tools([ToolCall(f"c{len(tools.executions)}", name, args)])
    assert reply.name == name  # the provider gets the name it called back
    return dict(reply.content)


def enum(tools: TurnTools, name: str, field: str) -> list[str]:
    declared = next(d for d in tools.declarations if d.name == name)
    return list(declared.parameters["properties"][field]["enum"])


def facade(name: str) -> Facade:
    found = SURFACE.get(name)
    assert found is not None
    return found


def test_every_shop_tool_stays_reachable_through_at_most_fifteen() -> None:
    reached = {t for f in SURFACE.facades for t in f.tools}
    reached |= {"open_quick_view", "open_product_page"}  # through open_page

    assert {spec.name for spec in FULL.specs} <= reached
    assert len(SURFACE.facades) <= 15


async def test_a_compact_call_is_the_internal_call() -> None:
    args = {"category": "laptops", "max_price": 5000}
    full = ToolRunner(FULL, max_rounds=3).for_turn(compact().context, VOCAB)

    tools = compact()
    assert await call(tools, "discover_products", args) == await call(full, "search_products", args)
    (ran,) = tools.executions
    assert (ran.name, ran.status) == ("search_products", "ok")
    assert ran.events == full.executions[0].events


async def test_an_internal_name_is_not_served_to_the_model() -> None:
    tools = compact()
    assert (await call(tools, "search_products", {"query": "tv"}))["error"] == "unknown_tool"
    assert tools.executions[0].status == "unknown_tool"


def test_only_what_the_site_and_role_serve_is_offered() -> None:
    names = {d.name for d in compact().declarations}
    assert not names & {"update_cart", "checkout", "confirm_order", "order_support"}  # no shop

    tools = compact(commerce=object(), allowed=frozenset({"lookup_order", "edit_cart"}))
    assert {d.name for d in tools.declarations} == {"order_support", "update_cart"}
    assert enum(tools, "order_support", "action") == ["lookup"]  # returns are not taken here
    assert "add" not in enum(tools, "update_cart", "action")


async def test_an_action_the_site_does_not_offer_is_refused() -> None:
    proof = {"order_id": 1, "order_key": "wc_order_abcdef", "email": "a@b.co", "item": "x"}
    tools = compact(commerce=object(), allowed=frozenset({"lookup_order"}))
    said = await call(tools, "order_support", {"action": "check_return", **proof})
    assert said["error"] == "unknown_tool"


@pytest.mark.parametrize(
    ("args", "wanted"),
    [
        ({"action": "add", "product_id": PHONE, "variant": "black"},
         ("propose_add_to_cart", {"product_id": PHONE, "variant": "black"})),
        ({"action": "confirm_add"}, ("confirm_add_to_cart", {"proposal_id": "latest_offer"})),
        ({"action": "set_quantity", "line": "1", "quantity": 3},
         ("edit_cart", {"action": "set_quantity", "line": "1", "quantity": 3})),
        ({"action": "remove", "line": "sony"}, ("edit_cart", {"action": "remove", "line": "sony"})),
    ],
)  # fmt: skip
def test_cart_actions_resolve_exactly(args: dict[str, Any], wanted: tuple[str, Any]) -> None:
    update = facade("update_cart")
    assert update.resolve(update.args.model_validate(args), compact().context) == wanted


@pytest.mark.parametrize(
    ("args", "why"),
    [
        ({"action": "remove", "line": "1", "quantity": 1}, "use set_quantity"),
        ({"action": "add", "line": "1"}, "needs product_id"),
        ({"action": "set_quantity", "line": "1"}, "needs quantity"),
        ({"action": "confirm_add", "product_id": PHONE}, "does not take product_id"),
        ({"action": "clear"}, "action"),
        ({"action": "remove", "line": "1", "force": True}, "force"),
    ],
)
async def test_mixed_cart_arguments_are_refused(args: dict[str, Any], why: str) -> None:
    tools = compact(commerce=object())
    said = await call(tools, "update_cart", args)
    assert said["error"] == "invalid_arguments" and why in said["hint"]
    assert tools.executions[0].events == ()


async def test_preview_controls_use_the_open_preview() -> None:
    page = PageState.model_validate(
        {"view": "listing", "route": "/", "quick_view": {"product_id": PHONE}}
    )
    tools = compact(page=page)
    await call(tools, "presentation_action", {"action": "show_image", "image": 2})
    (ran,) = tools.executions
    assert (ran.name, ran.status) == ("show_image", "ok")
    assert ran.args == {"product_id": PHONE, "image": 2}


async def test_a_preview_opened_this_turn_is_the_one_controlled() -> None:
    tools = compact()
    opened = await call(tools, "open_page", {"page": "quick_view", "product_id": PHONE})
    assert opened["specs"]  # the labels to point at come back with it
    done = await call(tools, "presentation_action", {"action": "switch_tab", "tab": "specs"})
    assert done["product_id"] == PHONE


async def test_refusals_name_the_tools_the_model_has() -> None:
    said = await call(
        compact(), "presentation_action", {"action": "show_image", "product_id": PHONE, "image": 1}
    )
    assert said["error"] == "preview_not_open"
    assert "open_page (page quick_view)" in said["hint"]
    assert "open_quick_view" not in said["hint"]

    no_comparison = await call(compact(), "presentation_action", {"action": "next_criterion"})
    assert no_comparison["hint"] == "No comparison is open on the screen"


def test_the_prompts_name_only_tools_the_model_has() -> None:
    hidden = {spec.name for spec in FULL.specs} - {f.name for f in SURFACE.facades}
    prompts = Path(__file__).parents[1] / "src/vagent/prompts"
    for file in ("base_v5.md", "voice_v2.md"):
        said = SURFACE.phrase((prompts / file).read_text(encoding="utf-8"))
        assert not {name for name in hidden if f"`{name}`" in said}


async def test_get_context_reads_only_its_fixed_keys() -> None:
    skill = Skill("price_objection", "They say it costs too much.", "Offer a cheaper one.", "1")
    tools = compact(skills={skill.skill_id: skill})

    index = await call(tools, "get_context", {"kind": "category_index"})
    section, row = next(iter(index["data"]["sections"].items()))
    inside = await call(tools, "get_context", {"kind": "category_index", "key": section})
    assert inside["data"]["products"] == row["products"] > 0
    listed = await call(tools, "get_context", {"kind": "skill"})
    assert listed["data"]["skills"] == {"price_objection": "They say it costs too much."}
    for kind in ("skill", "category_index"):
        refused = await call(tools, "get_context", {"kind": kind, "key": "../../etc/passwd"})
        assert "error" in refused


async def test_without_skills_none_are_advertised_and_limits_are_stated() -> None:
    tools = compact()
    assert "skill" not in enum(tools, "get_context", "kind")
    can = (await call(tools, "get_context", {"kind": "capabilities"}))["data"]
    assert not any("order" in what for what in can["can"])


async def test_the_second_section_is_named_freely_and_the_page_section_from_the_list() -> None:
    tools = compact()
    search = next(d for d in tools.declarations if d.name == "discover_products")
    assert "laptops" in enum(tools, "discover_products", "category")
    assert "enum" not in search.parameters["properties"]["category_2"]
    # Without the list the model opened the parent section ("audio" for headphones).
    assert "laptops" in enum(tools, "open_page", "category")

    refused = await call(tools, "open_page", {"page": "category", "category": "boats"})
    assert refused["error"] == "unknown_category"


async def test_a_tool_no_facade_stands_for_is_offered_once_as_it_is() -> None:
    class Nothing(BaseModel):
        pass

    async def advise(_args: Nothing, _ctx: ToolContext) -> ToolOutput:
        return ToolOutput(Nothing())

    own = ToolSpec("get_knowledge", "Researched advice.", Nothing, "read", "catalog", advise)
    runner = ToolRunner(FULL + CONTEXT_TOOLS + ToolRegistry((own,)), max_rounds=3, surface=SURFACE)
    tools = runner.for_turn(compact().context, VOCAB)

    names = [d.name for d in tools.declarations]
    assert len(names) == len(set(names)) and "get_knowledge" in names
    await call(tools, "get_knowledge", {})
    assert tools.executions[0].status == "ok"
