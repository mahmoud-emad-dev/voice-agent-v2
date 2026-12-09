"""Composition: the only module that chooses concrete adapters.

Switching the model is a settings change; nothing in the application layer changes.
"""

import time
import tomllib
from collections.abc import Awaitable, Callable, Collection, Mapping
from datetime import timedelta
from functools import partial
from pathlib import Path

import structlog
from sqlalchemy.ext.asyncio import AsyncEngine

from vagent.adapters.outbound.commerce.woocommerce import WooClient, WooCommerce, WooConnection
from vagent.adapters.outbound.docs.html_site import read_docs_site
from vagent.adapters.outbound.embeddings import make_embedder
from vagent.adapters.outbound.fact_files import FactFiles
from vagent.adapters.outbound.llm.fake import FakeTextModel
from vagent.adapters.outbound.llm.gemini_live import GeminiLiveTextModel
from vagent.adapters.outbound.llm.openai_chat import OpenAIChatModel
from vagent.adapters.outbound.postgres.returns_workflow import PostgresReturnWorkflows
from vagent.adapters.outbound.session.memory import InMemoryPreferenceStore, InMemorySessionStore
from vagent.adapters.outbound.storefront_data import StorefrontData
from vagent.application.cart import CartService
from vagent.application.checkout import CheckoutService
from vagent.application.context import ContextBudget, estimate_tokens
from vagent.application.execution import ExecutionPolicy
from vagent.application.memory import MemoryPolicy
from vagent.application.model_profiles import ModelProfile, OutputKind, Pricing
from vagent.application.page_context import PagePolicy
from vagent.application.ports import (
    CommercePort,
    EmbeddingPort,
    ModelError,
    PreferenceStore,
    SessionStore,
    TextModelPort,
    WorkflowPort,
)
from vagent.application.prompts import Fragment, PromptRegistry, render_language
from vagent.application.retrieval.dense import BuildPacing, build_index
from vagent.application.retrieval.documents import SearchDoc, policy_docs, product_docs
from vagent.application.retrieval.profile import RetrievalProfile
from vagent.application.retrieval.service import (
    DenseLeg,
    SiteRetrieval,
    docs_retriever,
    policy_retriever,
    product_retriever,
)
from vagent.application.returns import ReturnsDesk
from vagent.application.routing import Router
from vagent.application.services.catalog import CatalogService
from vagent.application.services.docs import DocsService
from vagent.application.services.knowledge import KnowledgeService
from vagent.application.sessions import Summarizer, SummaryPolicy
from vagent.application.store_profile import MAX_INDEX_TOKENS, StoreGuide
from vagent.application.tools.comparison import COMPARISON_TOOLS
from vagent.application.tools.context import CONTEXT_TOOLS
from vagent.application.tools.docs import DOCS_TOOLS
from vagent.application.tools.knowledge import KNOWLEDGE_TOOLS
from vagent.application.tools.memory import MEMORY_TOOLS
from vagent.application.tools.quick_view import QUICK_VIEW_TOOLS
from vagent.application.tools.runner import ToolRunner
from vagent.application.tools.shop import SHOP_TOOLS
from vagent.application.tools.spec import ToolRegistry
from vagent.application.tools.surface import CompactSurface
from vagent.application.turn_service import ContextPolicy, TurnService
from vagent.config import (
    CommerceSettings,
    ContextSettings,
    ModelSettings,
    RetrievalSettings,
    Settings,
)
from vagent.domain.catalog import Catalog, PolicyBook, Vocabulary
from vagent.domain.knowledge import KnowledgeBook
from vagent.domain.picks import PickBook
from vagent.domain.reviews import ReviewBook
from vagent.domain.sites import Site
from vagent.domain.turns import MAX_MESSAGE_CHARS, ModelInfo
from vagent.observability.measurement import TurnRecord, append_record

PACKAGE_DIR = Path(__file__).parent
PROMPT_DIR = PACKAGE_DIR / "prompts"
SITES_FILE = PACKAGE_DIR / "sites.toml"
FIXTURE_DIR = PACKAGE_DIR / "fixtures"
RETRIEVAL_FILE = PACKAGE_DIR / "retrieval.toml"
EMBEDDING_ROUTES = {"gemini": "https://generativelanguage.googleapis.com/v1beta"}


logger = structlog.stdlib.get_logger("vagent")


def load_sites(
    path: Path = SITES_FILE,
    extra: Path | None = None,
    only: Collection[str] = (),
    demo: bool = True,
) -> dict[str, Site]:
    """The packaged demo site profiles (unless `demo` is off), plus a server-local file's (a
    real store's address stays out of the repository). A site id in both is a configuration
    error. `only`: serve these and no others."""
    data = tomllib.loads(path.read_text(encoding="utf-8")) if demo else {}
    if extra is not None:
        more = tomllib.loads(extra.read_text(encoding="utf-8"))
        if twice := set(data) & set(more):
            raise ValueError(f"sites defined twice: {', '.join(sorted(twice))}")
        data |= more
    if only:
        if unknown := set(only) - set(data):
            raise ValueError(f"sites.only names unknown sites: {', '.join(sorted(unknown))}")
        data = {site_id: data[site_id] for site_id in only}
    return {site_id: Site(site_id=site_id, **fields) for site_id, fields in data.items()}


def woo_client(site: Site, settings: CommerceSettings) -> WooClient:
    """A client for the site's store, its key read from the site's secret reference."""
    assert site.commerce is not None
    if settings.secrets_dir is None:
        raise ValueError(f"site {site.site_id} has a commerce backend: set commerce.secrets_dir")
    folder = settings.secrets_dir / site.commerce.credentials
    connection = WooConnection(
        base_url=site.commerce.base_url or site.commerce.home_url,
        home_url=site.commerce.home_url,
        consumer_key=(folder / "rest-read-consumer-key").read_text(encoding="utf-8").strip(),
        consumer_secret=(folder / "rest-read-consumer-secret").read_text(encoding="utf-8").strip(),
        timeout_s=settings.timeout_s,
        retries=settings.retries,
    )
    return WooClient(connection)


def webhook_secret(site: Site, settings: CommerceSettings) -> bytes | None:
    """The site's webhook signing secret; None when it has none (polling alone then)."""
    if site.commerce is None or settings.secrets_dir is None:
        return None
    path = settings.secrets_dir / site.commerce.credentials / "webhook-secret"
    return path.read_bytes().strip() if path.exists() else None


def build_commerce(
    sites: Mapping[str, Site], settings: CommerceSettings
) -> dict[str, CommercePort]:
    """Each commerce site's backend, for live offers, the cart and orders."""
    return {
        site_id: WooCommerce(woo_client(site, settings), live_retries=settings.live_retries)
        for site_id, site in sites.items()
        if site.commerce is not None
    }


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
    """Each site's policy book: its data folder's, else its catalog fixture's, if any."""
    books = {}
    for site_id, site in sites.items():
        source = site.data or site.catalog
        path = FIXTURE_DIR / str(source) / "policies.json"
        if source and path.exists():
            books[site_id] = PolicyBook.model_validate_json(path.read_text(encoding="utf-8"))
    return books


def load_reviews(sites: Mapping[str, Site]) -> dict[str, ReviewBook]:
    """The review research in each site's data folder (reviews.json, if any): private,
    attributed opinion on product pairs, read only by the comparison tool."""
    books = {}
    for site_id, site in sites.items():
        path = FIXTURE_DIR / str(site.data) / "reviews.json"
        if site.data and path.exists():
            books[site_id] = ReviewBook.model_validate_json(path.read_text(encoding="utf-8"))
    return books


def load_picks(sites: Mapping[str, Site]) -> dict[str, PickBook]:
    """The store specialists' picks in each site's data folder (picks.toml, if any)."""
    books = {}
    for site_id, site in sites.items():
        path = FIXTURE_DIR / str(site.data) / "picks.toml"
        if site.data and path.exists():
            books[site_id] = PickBook.model_validate(tomllib.loads(path.read_text("utf-8")))
    return books


def load_guides(sites: Mapping[str, Site]) -> dict[str, StoreGuide]:
    """Each store's business profile and on-demand guides, from its data folder."""
    return {
        site_id: StoreGuide.load(FIXTURE_DIR / site.data)
        for site_id, site in sites.items()
        if site.data
    }


def check_permanent_context(
    prompts: PromptRegistry,
    sites: Mapping[str, Site],
    guides: Mapping[str, StoreGuide],
    total: int,
) -> None:
    """The context that is never dropped must fit beside the longest message, for every site:
    found at startup, not in a visitor's turn."""
    longest = estimate_tokens("\u0627" * MAX_MESSAGE_CHARS)
    for site_id, site in sites.items():
        core, guide = prompts.core_for(site), guides.get(site_id)
        rules = prompts.tool_rules(core, tools=True)
        fixed = [
            core.text,
            rules.text if rules else "",
            render_language(site, "ar"),
            prompts.render_site(site, tools=True, profile=guide.profile if guide else ""),
        ]
        needed = sum(map(estimate_tokens, fixed)) + MAX_INDEX_TOKENS + longest
        if needed > total:
            raise ValueError(
                f"site {site_id}: the permanent context needs about {needed} tokens, "
                f"context.total_budget_tokens is {total}"
            )


def load_knowledge(sites: Mapping[str, Site]) -> dict[str, KnowledgeService]:
    """The knowledge book in each site's data folder (knowledge.json, if any; without one the
    model is not offered the tool). A book built for another site stops startup."""
    services = {}
    for site_id, site in sites.items():
        path = FIXTURE_DIR / str(site.data) / "knowledge.json"
        if site.data and path.exists():
            book = KnowledgeBook.model_validate_json(path.read_text(encoding="utf-8"))
            if book.tenant_id != site_id:
                raise ValueError(f"site {site_id}: its knowledge.json is for {book.tenant_id}")
            services[site_id] = KnowledgeService(book)
    return services


def load_vocabularies(sites: dict[str, Site]) -> dict[str, Vocabulary]:
    """The vocabulary in each commerce site's data folder (vocabulary.json, if any). A site
    naming a data folder that is not there stops startup."""
    words = {}
    for site_id, site in sites.items():
        if not site.data:
            continue
        folder = FIXTURE_DIR / site.data
        if not folder.is_dir():
            raise ValueError(f"site {site_id}: no data folder {site.data}")
        if (path := folder / "vocabulary.json").exists():
            words[site_id] = Vocabulary.model_validate_json(path.read_text(encoding="utf-8"))
    return words


def fact_files(sites: Mapping[str, Site]) -> FactFiles:
    """The normalized product facts in each site's data folder (facts.json, if any)."""
    return FactFiles({i: FIXTURE_DIR / s.data / "facts.json" for i, s in sites.items() if s.data})


def load_docs(sites: Mapping[str, Site], settings: Settings) -> dict[str, DocsService]:
    """Each documentation site's help pages, read from the folder this deployment serves
    them from, with their retriever. A site naming docs that cannot be read stops startup."""
    found = {site_id: site.docs for site_id, site in sites.items() if site.docs}
    if not found:
        return {}
    root = settings.http.docs_dir
    if root is None or not root.is_dir():
        raise ValueError(f"sites {', '.join(found)} have docs: set http.docs_dir to a folder")
    profile = load_retrieval_profiles().get(settings.retrieval.docs_profile)
    if profile is None:
        raise ValueError(f"no retrieval profile {settings.retrieval.docs_profile!r}")
    services = {}
    for site_id, base in found.items():
        library = read_docs_site(root, base)
        services[site_id] = DocsService(library, docs_retriever(library, profile))
        logger.info("docs loaded", site_id=site_id, pages=len(library.pages),
                    version=library.version)  # fmt: skip
    return services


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
                spare_session_s=model.spare_session_s,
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
            keep_categories=context.policy_version == "ctx_v2",
        ),
    )


def _tools(settings: Settings) -> ToolRegistry:
    tools = SHOP_TOOLS + DOCS_TOOLS + QUICK_VIEW_TOOLS + COMPARISON_TOOLS + KNOWLEDGE_TOOLS
    if settings.memory.enabled:
        tools += MEMORY_TOOLS
    if settings.tools.surface == "compact":
        tools += CONTEXT_TOOLS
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


SiteBuilder = Callable[[CatalogService, PolicyBook | None], Awaitable[SiteRetrieval | None]]


class Retrieval:
    """Every site's retrievers, how to build one for a catalog that changes (a synchronized
    commerce catalog), and the embedding clients to close at shutdown."""

    def __init__(
        self,
        sites: dict[str, SiteRetrieval],
        embedders: dict[str, EmbeddingPort],
        build_site: SiteBuilder,
    ) -> None:
        self.sites = sites
        self.build_site = build_site
        self._embedders = embedders

    async def aclose(self) -> None:
        for embedder in self._embedders.values():
            await embedder.aclose()


async def build_retrieval(
    settings: RetrievalSettings,
    catalogs: Mapping[str, CatalogService],
    policies: Mapping[str, PolicyBook],
) -> Retrieval:
    """Build each site's retrievers. A dense leg loads its unit vectors from the cache or
    embeds them now, so the first visitor never waits on indexing. A provider that is down
    or over its quota does not stop the startup: a profile with a lexical leg serves on that
    leg alone (its results say so) until the next start, which resumes the saved build. Any
    other failure (a refused key, an unknown model) does: that is a configuration error."""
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
        except ModelError as error:
            outage = error.kind in ("rate_limited", "timeout", "unavailable")
            if not (outage and p.lexical.enabled):
                raise
            logger.error("dense index not built: lexical search only until the next start",
                         profile=p.label, model=space, error_kind=error.kind)  # fmt: skip
            return None
        finally:
            await builder.aclose()
        logger.info("dense index ready", profile=p.label, model=space, cached=build.cached,
                    units=len(docs), embedded=build.embedded, calls=build.calls,
                    bytes=build.bytes, tokens=build.tokens,
                    ms=round((time.perf_counter() - started) * 1000))  # fmt: skip
        return DenseLeg(index, embedders[space])

    products = profile(settings.products_profile, "product")
    policy = profile(settings.policies_profile, "policy")
    budget = settings.embedding_retry_budget_s

    async def build_site(catalog: CatalogService, book: PolicyBook | None) -> SiteRetrieval | None:
        if products is None:
            return None
        leg = await dense(products, product_docs(catalog, products.template))
        product_side = product_retriever(catalog, products, leg, embed_retry_budget_s=budget)
        policy_side = None
        if book is not None and policy is not None:
            policy_leg = await dense(policy, policy_docs(book))
            policy_side = policy_retriever(book, policy, policy_leg, embed_retry_budget_s=budget)
        return SiteRetrieval(product_side, policy_side)

    sites: dict[str, SiteRetrieval] = {}
    for site_id, catalog in catalogs.items():
        built = await build_site(catalog, policies.get(site_id))
        if built is not None:
            sites[site_id] = built
    return Retrieval(sites, embedders, build_site)


def build_turn_service(
    settings: Settings,
    model: TextModelPort,
    *,
    summary_model: TextModelPort | None = None,
    strong_model: TextModelPort | None = None,
    fallback_model: TextModelPort | None = None,
    sessions: SessionStore | None = None,
    preferences: PreferenceStore | None = None,
    record: Callable[[TurnRecord], None] | None = None,
    sites: dict[str, Site] | None = None,
    catalogs: Mapping[str, CatalogService] | None = None,
    policies: Mapping[str, PolicyBook] | None = None,
    retrieval: Retrieval | None = None,
    commerce: Mapping[str, CommercePort] | None = None,
    docs: Mapping[str, DocsService] | None = None,
    returns: Mapping[str, WorkflowPort] | None = None,
    checkout: CheckoutService | None = None,
) -> TurnService:
    """`summary_model` defaults to the turn model; `sessions` to a new in-memory store (the
    app passes the PostgreSQL store when a database is configured);
    `preferences` to a new in-memory store (PostgreSQL likewise);
    `strong_model`: what delegated work may escalate to (settings strong_model describes it);
    `fallback_model`: what answers when the turn model's provider fails (settings
    fallback_model describes it);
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
    sites = sites if sites is not None else load_sites()
    catalogs = catalogs if catalogs is not None else load_catalogs(sites)
    prompts = PromptRegistry(
        PROMPT_DIR,
        core=settings.turns.prompt_version,
        site=settings.turns.site_prompt_version,
        tools=settings.turns.tools_prompt_version,
        voice=settings.turns.voice_prompt_version,
    )
    guides = load_guides(sites)
    if settings.context.policy_version == "ctx_v2":
        check_permanent_context(prompts, sites, guides, settings.context.total_budget_tokens)
    return TurnService(
        model,
        sites=sites,
        prompts=prompts,
        guides=guides,
        record_context=(
            partial(append_record, settings.observability.context_log_path)
            if settings.observability.context_log_path
            else None
        ),
        profile=build_profile(model.info, settings.model),
        context=context_policy(settings.context),
        shopping_state=settings.context.shopping_state,
        sessions=sessions,
        summarizer=summarizer,
        record=record or partial(append_record, settings.observability.turn_ledger_path),
        catalogs=catalogs,
        policies=policies if policies is not None else load_policies(sites),
        reviews=load_reviews(sites),
        picks=load_picks(sites),
        knowledge=load_knowledge(sites),
        retrieval=retrieval.sites if retrieval else None,
        page_policy=PagePolicy(format=settings.page.format, max_items=settings.page.max_items),
        tools=ToolRunner(
            _tools(settings),
            max_rounds=settings.tools.max_rounds,
            surface=CompactSurface() if settings.tools.surface == "compact" else None,
        ),
        memory=_memory(settings, preferences),
        record_effects=partial(append_record, settings.observability.turn_ledger_path),
        commerce=commerce,
        cart=CartService(sessions, settle=timedelta(seconds=settings.commerce.effect_settle_s)),
        docs=docs if docs is not None else load_docs(sites, settings),
        router=build_router(settings, model),
        returns=returns,
        checkout=checkout,
        storefront={
            site_id: StorefrontData(site.comparison_data_url)
            for site_id, site in sites.items()
            if site.comparison_data_url
        },
        strong=(
            (
                strong_model,
                build_profile(strong_model.info, settings.strong_model or settings.model),
            )
            if strong_model
            else None
        ),
        fallback=(
            (
                fallback_model,
                build_profile(fallback_model.info, settings.fallback_model or settings.model),
            )
            if fallback_model
            else None
        ),
        execution=ExecutionPolicy(
            mode=settings.execution.voice_mode,
            specialists=settings.execution.specialists,
            escalation=settings.execution.escalation,
            strong_available=strong_model is not None,
            direct_max_tool_s=settings.execution.direct_max_tool_s,
            deadline_s=settings.execution.deadline_s,
            tool_timeout_s=settings.execution.tool_timeout_s,
            filler_after_s=settings.execution.filler_after_s,
        ),
    )


def build_returns(
    settings: Settings,
    sites: Mapping[str, Site],
    commerce: Mapping[str, CommercePort],
    engine: AsyncEngine,
) -> dict[str, WorkflowPort]:
    """The return workflows of the sites that take returns (`returns_window_days`), by
    site: a PostgreSQL state machine (docs/adr/0014)."""
    desks: dict[str, ReturnsDesk] = {}
    for site in sites.values():
        if site.returns_window_days is None:
            continue
        if site.commerce is None or site.commerce.provider == "woocommerce":
            raise ValueError(f"site {site.site_id}: returns need a shop that records them")
        desks[site.site_id] = ReturnsDesk(
            commerce[site.site_id], timedelta(days=site.returns_window_days)
        )
    settle = timedelta(seconds=settings.commerce.effect_settle_s)
    workflows = PostgresReturnWorkflows(engine, desks, settle=settle)
    return dict.fromkeys(desks, workflows)


def build_router(settings: Settings, model: TextModelPort) -> Router | None:
    """The router, unless routing is off. The small model is the turn model itself: the one
    model a deployment is cleared to call."""
    mode = settings.router.mode
    if mode == "off":
        return None
    return Router(mode, model if mode == "small_model" else None)
