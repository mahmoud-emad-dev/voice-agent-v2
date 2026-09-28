"""Composition: the only module that chooses concrete adapters.

Switching the model is a settings change; nothing in the application layer changes.
"""

import tomllib
from functools import partial
from pathlib import Path

from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.llm.gemini_live import GeminiLiveTextModel
from vagent.adapters.outbound.llm.openai_chat import OpenAIChatModel
from vagent.application.ports import TextModelPort
from vagent.application.turn_service import HistoryPolicy, Pricing, Prompt, TurnService
from vagent.config import ModelSettings, Settings
from vagent.domain.sites import Site
from vagent.observability.measurement import append_record

PACKAGE_DIR = Path(__file__).parent
PROMPT_DIR = PACKAGE_DIR / "prompts"
SITES_FILE = PACKAGE_DIR / "sites.toml"


def load_sites(path: Path = SITES_FILE) -> dict[str, Site]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return {site_id: Site(site_id=site_id, **fields) for site_id, fields in data.items()}


def build_model(model: ModelSettings) -> TextModelPort:
    match model.protocol:
        case "fake":
            return FakeTextModel()
        case "openai_chat":
            # Settings validation guarantees a key for real protocols.
            assert model.api_key is not None
            return OpenAIChatModel(
                route=model.route,
                model_id=model.model_id,
                base_url=model.base_url,
                api_key=model.api_key.get_secret_value(),
                temperature=model.temperature,
                max_output_tokens=model.max_output_tokens,
                timeout_s=model.timeout_s,
                reasoning_effort=model.reasoning_effort,
            )
        case "gemini_live":
            assert model.api_key is not None
            return GeminiLiveTextModel(
                route=model.route,
                model_id=model.model_id,
                url=model.base_url,
                api_key=model.api_key.get_secret_value(),
                max_output_tokens=model.max_output_tokens,
                timeout_s=model.timeout_s,
            )


def build_turn_service(settings: Settings, model: TextModelPort) -> TurnService:
    return TurnService(
        model,
        sites=load_sites(),
        prompt=Prompt.load(PROMPT_DIR, settings.turns.prompt_version),
        history=HistoryPolicy(
            max_messages=settings.turns.history_max_messages,
            max_chars=settings.turns.history_max_chars,
        ),
        pricing=Pricing(
            input_per_m=settings.model.price_input_per_m,
            output_per_m=settings.model.price_output_per_m,
            cached_input_per_m=settings.model.price_cached_input_per_m,
        ),
        record=partial(append_record, settings.observability.turn_ledger_path),
    )
