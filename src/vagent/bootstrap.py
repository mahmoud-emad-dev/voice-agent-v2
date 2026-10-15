"""Composition: the only module that chooses concrete adapters.

Switching the model is a settings change; nothing in the application layer changes.
"""

import tomllib
from collections.abc import Callable
from functools import partial
from pathlib import Path

from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.llm.gemini_live import GeminiLiveTextModel
from vagent.adapters.outbound.llm.openai_chat import OpenAIChatModel
from vagent.adapters.outbound.session.memory import InMemorySessionStore
from vagent.application.context import ContextBudget
from vagent.application.model_profiles import ModelProfile, OutputKind, Pricing
from vagent.application.page_context import PagePolicy
from vagent.application.ports import SessionStore, TextModelPort
from vagent.application.prompts import Fragment, PromptRegistry
from vagent.application.services.catalog import CatalogService
from vagent.application.sessions import Summarizer, SummaryPolicy
from vagent.application.tools.runner import ToolRunner
from vagent.application.tools.shop import SHOP_TOOLS
from vagent.application.turn_service import ContextPolicy, TurnService
from vagent.config import ContextSettings, ModelSettings, Settings
from vagent.domain.catalog import Catalog, PolicyBook
from vagent.domain.sites import Site
from vagent.domain.turns import ModelInfo
from vagent.observability.measurement import TurnRecord, append_record

PACKAGE_DIR = Path(__file__).parent
PROMPT_DIR = PACKAGE_DIR / "prompts"
SITES_FILE = PACKAGE_DIR / "sites.toml"
FIXTURE_DIR = PACKAGE_DIR / "fixtures"


def load_sites(path: Path = SITES_FILE) -> dict[str, Site]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return {site_id: Site(site_id=site_id, **fields) for site_id, fields in data.items()}


def load_catalogs(sites: dict[str, Site]) -> dict[str, CatalogService]:
    """Each site's catalog service, for sites that have a catalog fixture."""
    return {
        site_id: CatalogService(
            Catalog.model_validate_json(
                (FIXTURE_DIR / site.catalog / "catalog.json").read_text(encoding="utf-8")
            )
        )
        for site_id, site in sites.items()
        if site.catalog
    }


def load_policies(sites: dict[str, Site]) -> dict[str, PolicyBook]:
    """Each site's policy book, for sites whose catalog fixture has one."""
    books = {}
    for site_id, site in sites.items():
        path = FIXTURE_DIR / str(site.catalog) / "policies.json"
        if site.catalog and path.exists():
            books[site_id] = PolicyBook.model_validate_json(path.read_text(encoding="utf-8"))
    return books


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
                usage_wait_s=model.usage_wait_s,
            )


# How each protocol returns its reply (a protocol fact the adapter handles).
_OUTPUT: dict[str, OutputKind] = {
    "fake": "text",
    "openai_chat": "text",
    "gemini_live": "audio_transcript",
}


def build_profile(info: ModelInfo, model: ModelSettings) -> ModelProfile:
    """Identity from the adapter that will answer; limits and prices from its settings."""
    return ModelProfile(
        route=info.route,
        protocol=info.protocol,
        model_id=info.model_id,
        lane=info.lane,
        context_window_tokens=model.context_window_tokens,
        max_output_tokens=model.max_output_tokens,
        output=_OUTPUT[info.protocol],
        streaming=True,  # every adapter streams, so time to first token is always measured
        reasoning_effort=model.reasoning_effort,
        prompt_caching=model.prompt_caching,
        tools=model.tools,
        pricing=Pricing(
            input_per_m=model.price_input_per_m,
            output_per_m=model.price_output_per_m,
            cached_input_per_m=model.price_cached_input_per_m,
        ),
    )


def context_policy(context: ContextSettings) -> ContextPolicy:
    return ContextPolicy(
        version=context.policy_version,
        recent_max_messages=context.recent_max_messages,
        budget=ContextBudget(
            total=context.total_budget_tokens,
            site_profile=context.site_budget_tokens,
            session_summary=context.summary_budget_tokens,
            recent_turns=context.recent_budget_tokens,
            page_context=context.page_budget_tokens,
            min_recent_messages=context.min_recent_messages,
        ),
    )


def build_turn_service(
    settings: Settings,
    model: TextModelPort,
    *,
    summary_model: TextModelPort | None = None,
    sessions: SessionStore | None = None,
    record: Callable[[TurnRecord], None] | None = None,
) -> TurnService:
    """`summary_model` defaults to the turn model; `sessions` to a new in-memory store;
    `record` (turn records) to appending to the configured turn ledger."""
    if sessions is None:
        sessions = InMemorySessionStore(
            idle_ttl_s=settings.sessions.idle_ttl_s, max_sessions=settings.sessions.max_sessions
        )
    summary_settings = settings.summary_model if summary_model else None
    summary_model = summary_model or model
    summarizer = Summarizer(
        summary_model,
        build_profile(summary_model.info, summary_settings or settings.model).pricing,
        Fragment.load(PROMPT_DIR, settings.sessions.summary_prompt_version),
        SummaryPolicy(
            max_messages=settings.context.recent_max_messages,
            trigger_tokens=settings.sessions.summary_trigger_tokens,
            keep_recent_messages=settings.sessions.keep_recent_messages,
        ),
        sessions,
    )
    sites = load_sites()
    return TurnService(
        model,
        sites=sites,
        prompts=PromptRegistry(
            PROMPT_DIR, core=settings.turns.prompt_version, site=settings.turns.site_prompt_version
        ),
        profile=build_profile(model.info, settings.model),
        context=context_policy(settings.context),
        sessions=sessions,
        summarizer=summarizer,
        record=record or partial(append_record, settings.observability.turn_ledger_path),
        catalogs=load_catalogs(sites),
        policies=load_policies(sites),
        page_policy=PagePolicy(format=settings.page.format, max_items=settings.page.max_items),
        tools=ToolRunner(
            SHOP_TOOLS.only(settings.tools.only) if settings.tools.only else SHOP_TOOLS,
            max_rounds=settings.tools.max_rounds,
        ),
        record_effects=partial(append_record, settings.observability.turn_ledger_path),
    )
