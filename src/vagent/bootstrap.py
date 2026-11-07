"""Composition: the only module that chooses concrete adapters.

Switching the model is a settings change; nothing in the application layer changes.
"""

import time
import tomllib
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path

import structlog

from vagent.adapters.outbound.embeddings import make_embedder
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.llm.gemini_live import GeminiLiveTextModel
from vagent.adapters.outbound.llm.openai_chat import OpenAIChatModel
from vagent.adapters.outbound.session.memory import InMemoryPreferenceStore, InMemorySessionStore
from vagent.application.context import ContextBudget
from vagent.application.memory import MemoryPolicy
from vagent.application.model_profiles import ModelProfile, OutputKind, Pricing
from vagent.application.page_context import PagePolicy
from vagent.application.ports import EmbeddingPort, PreferenceStore, SessionStore, TextModelPort
from vagent.application.prompts import Fragment, PromptRegistry
from vagent.application.retrieval.dense import BuildPacing, build_index
from vagent.application.retrieval.documents import SearchDoc, policy_docs, product_docs
from vagent.application.retrieval.profile import RetrievalProfile
from vagent.application.retrieval.service import (
    DenseLeg,
    SiteRetrieval,
    policy_retriever,
    product_retriever,
)
from vagent.application.services.catalog import CatalogService
from vagent.application.sessions import Summarizer, SummaryPolicy
from vagent.application.tools.memory import MEMORY_TOOLS
from vagent.application.tools.runner import ToolRunner
from vagent.application.tools.shop import SHOP_TOOLS
from vagent.application.tools.spec import ToolRegistry
from vagent.application.turn_service import ContextPolicy, TurnService
from vagent.config import ContextSettings, ModelSettings, RetrievalSettings, Settings
from vagent.domain.catalog import Catalog, PolicyBook
from vagent.domain.sites import Site
from vagent.domain.turns import ModelInfo
from vagent.observability.measurement import TurnRecord, append_record

PACKAGE_DIR = Path(__file__).parent
PROMPT_DIR = PACKAGE_DIR / "prompts"
SITES_FILE = PACKAGE_DIR / "sites.toml"
FIXTURE_DIR = PACKAGE_DIR / "fixtures"
RETRIEVAL_FILE = PACKAGE_DIR / "retrieval.toml"
EMBEDDING_ROUTES = {"gemini": "https://generativelanguage.googleapis.com/v1beta"}

logger = structlog.stdlib.get_logger("vagent")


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
            visitor_preferences=context.memory_budget_tokens,
        ),
    )


def _tools(settings: Settings) -> ToolRegistry:
    tools = SHOP_TOOLS + MEMORY_TOOLS if settings.memory.enabled else SHOP_TOOLS
    return tools.only(settings.tools.only) if settings.tools.only else tools


def _memory(
    settings: Settings, store: PreferenceStore | None
) -> tuple[PreferenceStore, MemoryPolicy] | None:
    if not settings.memory.enabled:
        return None
    memory = settings.memory
    policy = MemoryPolicy(
        store_inferred=memory.store_inferred,
        min_confidence_to_use=memory.min_confidence_to_use,
        retention_days=memory.retention_days,
        inferred_days=memory.inferred_days,
        max_in_context=memory.max_in_context,
    )
    return store or InMemoryPreferenceStore(), policy


def load_retrieval_profiles(path: Path = RETRIEVAL_FILE) -> dict[str, RetrievalProfile]:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    return {name: RetrievalProfile(name=name, **values) for name, values in raw.items()}


class Retrieval:
    """Every site's retrievers, and the embedding clients to close at shutdown."""

    def __init__(self, sites: dict[str, SiteRetrieval], embedders: list[EmbeddingPort]) -> None:
        self.sites = sites
        self._embedders = embedders

    async def aclose(self) -> None:
        for embedder in self._embedders:
            await embedder.aclose()


async def build_retrieval(
    settings: RetrievalSettings,
    catalogs: Mapping[str, CatalogService],
    policies: Mapping[str, PolicyBook],
) -> Retrieval:
    """Build each site's retrievers. A dense leg loads its unit vectors from the cache or
    embeds them now, so the first visitor never waits on indexing; a failure here stops
    the startup (a configured dense leg that cannot be built is a configuration error)."""
    profiles = load_retrieval_profiles()
    embedders: dict[str, EmbeddingPort] = {}

    def profile(name: str | None, unit: str) -> RetrievalProfile | None:
        if name is None:
            return None
        if name not in profiles or profiles[name].unit != unit:
            raise ValueError(f"no {unit} retrieval profile {name!r} in {RETRIEVAL_FILE.name}")
        return profiles[name]

    def embedder(model: str, dims: int, timeout_s: float) -> EmbeddingPort:
        route = model.partition("/")[0]
        key = settings.embedding_api_key
        return make_embedder(
            model,
            dims,
            base_url=settings.embedding_base_url or EMBEDDING_ROUTES.get(route, ""),
            api_key=key.get_secret_value() if key else None,
            timeout_s=timeout_s,
        )

    pacing = BuildPacing(
        texts_per_minute=settings.embedding_build_texts_per_minute or None,
        retry_budget_s=settings.embedding_build_retry_budget_s,
    )

    async def dense(p: RetrievalProfile, docs: list[SearchDoc]) -> DenseLeg | None:
        if not p.dense.enabled:
            return None
        assert p.dense.model and p.dense.dims  # the profile validates this
        space = f"{p.dense.model}@{p.dense.dims}"
        if space not in embedders:
            embedders[space] = embedder(p.dense.model, p.dense.dims, settings.embedding_timeout_s)
        # Index builds get their own client (build timeout); queries keep the short one.
        builder = embedder(p.dense.model, p.dense.dims, settings.embedding_build_timeout_s)
        started = time.perf_counter()
        try:
            index, build = await build_index(docs, builder, settings.vector_dir, pacing)
        finally:
            await builder.aclose()
        logger.info("dense index ready", profile=p.label, model=space, cached=build.cached,
                    units=len(docs), embedded=build.embedded, calls=build.calls,
                    bytes=build.bytes, tokens=build.tokens,
                    ms=round((time.perf_counter() - started) * 1000))  # fmt: skip
        return DenseLeg(index, embedders[space])

    products = profile(settings.products_profile, "product")
    policy = profile(settings.policies_profile, "policy")
    sites: dict[str, SiteRetrieval] = {}
    for site_id, catalog in catalogs.items():
        if products is None:
            continue
        leg = await dense(products, product_docs(catalog, products.template))
        budget = settings.embedding_retry_budget_s
        product_side = product_retriever(catalog, products, leg, embed_retry_budget_s=budget)
        policy_side = None
        book = policies.get(site_id)
        if book is not None and policy is not None:
            policy_leg = await dense(policy, policy_docs(book))
            policy_side = policy_retriever(book, policy, policy_leg, embed_retry_budget_s=budget)
        sites[site_id] = SiteRetrieval(product_side, policy_side)
    return Retrieval(sites, list(embedders.values()))


def build_turn_service(
    settings: Settings,
    model: TextModelPort,
    *,
    summary_model: TextModelPort | None = None,
    sessions: SessionStore | None = None,
    preferences: PreferenceStore | None = None,
    record: Callable[[TurnRecord], None] | None = None,
    sites: dict[str, Site] | None = None,
    catalogs: Mapping[str, CatalogService] | None = None,
    policies: Mapping[str, PolicyBook] | None = None,
    retrieval: Retrieval | None = None,
) -> TurnService:
    """`summary_model` defaults to the turn model; `sessions` to a new in-memory store (the
    app passes the PostgreSQL store when a database is configured);
    `preferences` to a new in-memory store (PostgreSQL likewise);
    `record` (turn records) to appending to the configured turn ledger; site data to the
    fixtures; no `retrieval`: free-text search uses the catalog's word matching."""
    if sessions is None:
        sessions = InMemorySessionStore(
            idle_ttl_s=settings.sessions.idle_ttl_s,
            max_sessions=settings.sessions.max_sessions,
            lease_ttl_s=settings.sessions.lease_ttl_s,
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
    sites = sites or load_sites()
    catalogs = catalogs if catalogs is not None else load_catalogs(sites)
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
        catalogs=catalogs,
        policies=policies if policies is not None else load_policies(sites),
        retrieval=retrieval.sites if retrieval else None,
        page_policy=PagePolicy(format=settings.page.format, max_items=settings.page.max_items),
        tools=ToolRunner(_tools(settings), max_rounds=settings.tools.max_rounds),
        memory=_memory(settings, preferences),
        record_effects=partial(append_record, settings.observability.turn_ledger_path),
    )
