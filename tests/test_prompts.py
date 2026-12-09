"""PromptRegistry: versioned fragments, site profiles and evidence-gated model overlays."""

import shutil
from pathlib import Path

import pytest

from vagent.application.prompts import PromptRegistry, render_language
from vagent.bootstrap import load_sites

PROMPTS = Path(__file__).parents[1] / "src" / "vagent" / "prompts"
OVERLAY_ENTRY = """
[terse_v1]
profiles = ["route-a:model-a"]
file = "terse_v1.md"
reason = "model-a over-explains in 6 of 10 concise cases"
evidence = "golden run before/after"
date = "2026-10-03"
"""


def registry(prompt_dir: Path = PROMPTS) -> PromptRegistry:
    return PromptRegistry(prompt_dir, core="base_v2", site="site_v2")


def with_overlay(tmp_path: Path, text: str, entry: str = OVERLAY_ENTRY) -> Path:
    prompt_dir = tmp_path / "prompts"
    shutil.copytree(PROMPTS, prompt_dir)
    (prompt_dir / "overlays.toml").write_text(entry, encoding="utf-8")
    (prompt_dir / "terse_v1.md").write_text(text, encoding="utf-8")
    return prompt_dir


def test_every_site_profile_renders_completely() -> None:
    prompts = registry()

    for site in load_sites().values():
        text = prompts.render_site(site)
        assert site.name in text and site.currency in text and "$" not in text


def test_with_tools_the_site_profile_says_what_the_tools_can_do() -> None:
    site = load_sites()["demo-electronics"]
    prompts = registry()

    without, with_tools = prompts.render_site(site), prompts.render_site(site, tools=True)

    assert "cannot see the catalog" in without and "compare the shop's products" not in without
    assert "cannot see the catalog" not in with_tools
    assert "compare the shop's products" in with_tools and "cannot place orders" in with_tools


def test_no_overlay_exists_by_default() -> None:
    prompts = registry()

    assert prompts.overlay_for("groq:qwen/qwen3.8-27b") is None
    assert prompts.overlay_for("fake:fake-echo") is None


def test_an_overlay_applies_only_to_its_profile_and_changes_the_prompt_hash(
    tmp_path: Path,
) -> None:
    prompts = registry(with_overlay(tmp_path, "Answer in at most two sentences."))

    overlay = prompts.overlay_for("route-a:model-a")
    assert overlay is not None and overlay.version == "terse_v1"
    assert overlay.source.startswith("overlay:terse_v1#")
    assert prompts.overlay_for("route-b:model-a") is None
    assert prompts.prompt_sha(overlay) != prompts.prompt_sha(None) == registry().prompt_sha(None)


@pytest.mark.parametrize(
    ("text", "entry"),
    [
        ("x" * 801, OVERLAY_ENTRY),  # an overlay is a short mitigation, not a second prompt
        ("Be brief.", OVERLAY_ENTRY.replace('evidence = "golden run before/after"\n', "")),
    ],
)
def test_an_overlay_without_evidence_or_too_long_is_refused(
    tmp_path: Path, text: str, entry: str
) -> None:
    with pytest.raises(ValueError):
        registry(with_overlay(tmp_path, text, entry))


def test_the_language_rule_keeps_two_languages_and_the_site_dialect() -> None:
    site = load_sites()["demo-electronics"].model_copy(update={"dialect": "saudi"})

    arabic = render_language(site, "ar", "do you have headphones?")
    english = render_language(site, "en", "do you have headphones?")

    assert "only Arabic and English" in arabic and "everyday Saudi Arabic" in arabic
    # The widget's choice decides every reply, the first one included; a message in the
    # other language is answered in the chosen one, with a pointer to the switch.
    assert "chose Arabic" in arabic and "every reply, the first one included, in Arabic" in arabic
    assert "If they write or speak English" in arabic and "ع / EN" in arabic
    assert "chose English" in english and "If they write or speak Arabic" in english
    assert "Saudi" not in english  # no Arabic replies to give a dialect to
    # The pointer to the switch only for a message in the other language, never routinely;
    # otherwise only as the answer to someone who asks for the other language.
    for routine in (english, render_language(site, "ar", "عندكم؟")):
        assert "This message is in" not in routine and "if they ask you to use" in routine
    # A product's name is not a visitor who speaks English.
    for name in ("Sony WH-1000XM6", "iPhone 17 Pro Max", "MacBook Air M5"):
        assert "This message is in" not in render_language(site, "ar", name)
    assert "This message is in English" in arabic and "all of it in Arabic" in arabic
    plain = render_language(site.model_copy(update={"dialect": None}), "ar")
    assert "Saudi" not in plain
