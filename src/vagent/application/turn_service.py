"""TurnService: the one place a text turn is executed.

request -> site -> scope (tenant, site, visitor) -> session (created, or loaded by id within
the scope) -> the session's turn lease -> summary of older messages if due
-> context sections (policy, site profile, summary, recent turns, page, user input)
-> assembled context -> model (with the site's tools: model -> ToolRunner -> model, bounded)
-> session append -> result, ledger record, log.
Cascade voice will call this service directly. Native realtime voice has its own coordinator
(application/voice.py) for the connection's lifecycle; it gets everything else from here:
the session, the context (`voice_start`), the tools and dispatcher of each spoken turn
(`voice_tools`) and the fenced append of its finished turns (`voice_append`). Work a voice
front delegates runs here too (`delegated`): the same turn, with the role or specialist and
the model tier already chosen, and nothing stored, as the voice session stores what was said.
"""

import asyncio
import contextlib
import hashlib
import json
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal

import structlog

from vagent.application.cart import CartService, Confirmation
from vagent.application.checkout import CheckoutService
from vagent.application.context import (
    TOKEN_ESTIMATE_METHOD,
    AssembledContext,
    ContextBudget,
    ContextSection,
    assemble,
    estimate_tokens,
)
from vagent.application.execution import DIRECT, Decision, ExecutionPolicy, Surface
from vagent.application.interaction import InteractionDispatcher
from vagent.application.memory import MemoryPolicy, VisitorMemory, render, select
from vagent.application.model_profiles import ModelProfile
from vagent.application.page_answers import CONFIRMED, PageAnswers
from vagent.application.page_context import (
    DEFAULT_PAGE_POLICY,
    SALIENT_TURNS,
    PagePolicy,
    RecentSet,
    RenderedPage,
    render_page,
)
from vagent.application.ports import (
    CommercePort,
    LeaseLost,
    ModelError,
    ModelResponse,
    PreferenceStore,
    SessionStore,
    StateUnavailable,
    StorefrontDataPort,
    TextModelPort,
    ToolDeclaration,
    UnknownSession,
    WorkflowPort,
)
from vagent.application.prompts import (
    Fragment,
    Overlay,
    PromptRegistry,
    in_other_language,
    render_language,
)
from vagent.application.retrieval.service import SiteRetrieval
from vagent.application.routing import Route, Router
from vagent.application.services.catalog import CatalogService
from vagent.application.services.docs import DocsService
from vagent.application.services.knowledge import KnowledgeService
from vagent.application.services.written_names import WrittenNames
from vagent.application.sessions import Summarizer
from vagent.application.shopping import after_turn, checkout_line, named_in, render_shopping
from vagent.application.store_profile import GuideChoice, StoreGuide, department_index
from vagent.application.tools.runner import ToolExecution, ToolLoopLimit, ToolRunner, TurnTools
from vagent.application.tools.shop import site_vocab
from vagent.application.tools.spec import ToolContext
from vagent.domain.catalog import PolicyBook
from vagent.domain.delegation import DelegationRequest, Fact, VoiceExecutionMode
from vagent.domain.events import CartLineProposed, DomainEvent, ProductsFound, ProductViewed
from vagent.domain.memory import Preference
from vagent.domain.page import PageState, is_stale
from vagent.domain.picks import PickBook
from vagent.domain.reviews import ReviewBook
from vagent.domain.roles import ROLES, ModelTier, RoleProfile
from vagent.domain.sessions import (
    RecommendationSet,
    Scope,
    Session,
    SessionKey,
    SessionMessage,
)
from vagent.domain.shopping import ShoppingState
from vagent.domain.sites import Site
from vagent.domain.turns import (
    MAX_MESSAGE_CHARS,
    CartConfirmRequest,
    Message,
    TextDelta,
    ToolFinished,
    ToolStarted,
    ToolUse,
    TurnDone,
    TurnEvent,
    TurnRequest,
    TurnResult,
    TurnStarted,
    UIAckRequest,
    UICommands,
    Usage,
)
from vagent.domain.ui_commands import (
    HighlightProducts,
    ShowCartProposal,
    ShowProductPreview,
    ShowProducts,
    UICommand,
)
from vagent.domain.workflows import UnknownWorkflow
from vagent.observability.measurement import (
    CartEffectRecord,
    ContextRecord,
    EventRecord,
    SectionRecord,
    SummaryRecord,
    ToolCallRecord,
    TurnRecord,
    TurnText,
    UIAckRecord,
    UICommandRecord,
)

logger = structlog.stdlib.get_logger("vagent.turns")


# Tool arguments that are the visitor's verbatim words (the memory tools' quote) or a proof
# of who they are (an order's key and billing email, the details of a delivery): used during the
# turn, never written to records or spans.
_DELIVERY_DETAILS = frozenset(
    {"first_name", "last_name", "phone", "email", "city", "address_1", "postcode"}
)
_NOT_RECORDED = frozenset({"quote", "order_key"}) | _DELIVERY_DETAILS


def recorded_args(args: dict[str, object] | None) -> dict[str, object] | None:
    return None if args is None else {k: v for k, v in args.items() if k not in _NOT_RECORDED}


def kept_words(words: str, calls: Sequence[ToolExecution]) -> str:
    """What the conversation keeps of a visitor's turn. One whose delivery details the agent
    entered in the checkout is kept as that, without the details themselves."""
    filled = [c.args or {} for c in calls if c.name == "fill_checkout"]
    gave = any(value for args in filled for k, value in args.items() if k in _DELIVERY_DETAILS)
    if not gave:
        return words
    arabic = re.search("[\u0600-\u06ff]", words)
    return "[أعطى بيانات التوصيل]" if arabic else "[gave the delivery details]"


class UnknownSite(Exception):
    def __init__(self, site_id: str) -> None:
        super().__init__(f"unknown site: {site_id}")
        self.site_id = site_id


@dataclass(frozen=True)
class ContextPolicy:
    """How a turn's context is built: the recent-message window and the token budgets.

    The version names the algorithm; the hash of the effective numbers is recorded with it,
    so a budget changed in settings is visible in the data without a code change.
    """

    version: str
    recent_max_messages: int
    budget: ContextBudget

    @property
    def id(self) -> str:
        numbers = json.dumps([self.recent_max_messages, asdict(self.budget)], sort_keys=True)
        return f"{self.version}#{hashlib.sha256(numbers.encode()).hexdigest()[:6]}"

    def fitted_to(self, profile: ModelProfile) -> ContextPolicy:
        """The same policy with its total budget capped by the model's input limit."""
        total = min(self.budget.total, profile.input_limit())
        return replace(self, budget=replace(self.budget, total=total))


class SessionBusy(Exception):
    """A turn for this session is still running; turns in one session run one at a time."""


@dataclass(frozen=True)
class PageContext:
    """Text from the page the visitor is on, always untrusted data.

    Normally rendered from the request's PageState; evaluations can pass page text directly.
    """

    text: str
    source: str


# The user input section of a voice context: the visitor's words arrive as audio.
VOICE_INPUT = "(The visitor is speaking now; their words follow as audio.)"


@dataclass(frozen=True)
class VoiceStart:
    """What a voice connection starts from: built by the same rules as a text turn."""

    site: Site
    session: Session
    system: str
    history: list[Message]
    tools: list[ToolDeclaration]
    prompt_version: str
    estimated_tokens: int
    sections: list[SectionRecord]
    lang: Literal["ar", "en"] = "ar"  # the visitor's choice: the language voice speaks in
    # Which tools this connection's model calls itself and which work it delegates.
    surface: Surface = DIRECT


@dataclass(frozen=True)
class DelegatedTurn:
    """What one run of delegated work produced, before anything is said about it."""

    result: TurnResult
    executions: list[ToolExecution]
    evidence: list[Fact]  # shop facts loaded before the model ran
    tier: ModelTier  # the tier that answered
    model_calls: int
    visitor_said: list[str]  # the visitor's own words this run could rest on


@dataclass(frozen=True)
class _Engine:
    """A model tier ready to answer: its model, what is known of it, and what fits it."""

    model: TextModelPort
    profile: ModelProfile
    context: ContextPolicy
    overlay: Overlay | None  # chosen once: it belongs to a model profile, not to a request


# Failures another model may answer instead: the provider's trouble, not the request's. A
# refused key (401, 403) is the provider's side too; any other refusal would be refused again.
_PROVIDER_TROUBLE = frozenset({"timeout", "rate_limited", "unavailable"})
# After such a failure the model is left alone this long and its backup answers at once, so
# an outage costs one visitor the wait, not every visitor.
MODEL_REST_S = 30.0
# When a finished turn could not free its session (the database was busy or restarting), it
# tries again after each of these waits: about as long as the default lease lasts.
RELEASE_RETRIES_S = (0.5, 1.0, 2.0, 4.0, 8.0, *(15.0,) * 7)
# At shutdown, unfinished records and releases get this long (systemd kills after 30 s).
CLOSE_WAIT_S = 10.0


@dataclass(frozen=True)
class _Work:
    """Delegated work a turn serves, in place of routing the message."""

    request: DelegationRequest
    decision: Decision
    evidence: list[Fact]
    lang: Literal["ar", "en"]  # of the visitor's words: the answer's language


class TurnService:
    def __init__(
        self,
        model: TextModelPort,
        *,
        sites: Mapping[str, Site],
        prompts: PromptRegistry,
        profile: ModelProfile,
        context: ContextPolicy,
        sessions: SessionStore,
        summarizer: Summarizer,
        record: Callable[[TurnRecord], None],
        catalogs: Mapping[str, CatalogService] | None = None,
        policies: Mapping[str, PolicyBook] | None = None,
        reviews: Mapping[str, ReviewBook] | None = None,
        picks: Mapping[str, PickBook] | None = None,
        knowledge: Mapping[str, KnowledgeService] | None = None,
        page_policy: PagePolicy = DEFAULT_PAGE_POLICY,
        tools: ToolRunner | None = None,
        record_effects: Callable[[UIAckRecord | CartEffectRecord], None] | None = None,
        cart: CartService | None = None,
        retrieval: Mapping[str, SiteRetrieval] | None = None,
        memory: tuple[PreferenceStore, MemoryPolicy] | None = None,
        commerce: Mapping[str, CommercePort] | None = None,
        docs: Mapping[str, DocsService] | None = None,
        router: Router | None = None,
        returns: Mapping[str, WorkflowPort] | None = None,
        storefront: Mapping[str, StorefrontDataPort] | None = None,
        checkout: CheckoutService | None = None,
        strong: tuple[TextModelPort, ModelProfile] | None = None,
        fallback: tuple[TextModelPort, ModelProfile] | None = None,
        execution: ExecutionPolicy | None = None,
        guides: Mapping[str, StoreGuide] | None = None,
        record_context: Callable[[ContextRecord], None] | None = None,
        shopping_state: bool = False,
    ) -> None:
        self._sites = sites
        self._guides = guides or {}  # stores' business profiles and on-demand guides
        self._record_context = record_context
        self.shopping_state = shopping_state
        self._prompts = prompts

        # The deployment's model and, when it has one, the stronger one some work may use.
        def engine(model: TextModelPort, profile: ModelProfile) -> _Engine:
            overlay = prompts.overlay_for(profile.id)
            return _Engine(model, profile, context.fitted_to(profile), overlay)

        self._engines: dict[ModelTier, _Engine] = {
            "cheap": engine(model, profile),
            "strong": engine(*(strong or (model, profile))),
        }
        self._has_strong = strong is not None
        # Who answers when a model's provider fails: the strong model's work goes to the
        # deployment's model, that one's to the approved fallback. One step, never a chain.
        self._fallback = engine(*fallback) if fallback else None
        self._resting: dict[str, float] = {}  # model profile id -> when it may be asked again
        # How voice work is executed: what a connection does itself, what it delegates.
        self.execution = execution or ExecutionPolicy()
        self._sessions = sessions
        self._summarizer = summarizer
        self._record = record
        # Records that are not turns: widget acks, cart effects.
        self._record_effects = record_effects or (lambda _: None)
        # The same mappings the caller holds: a synchronized catalog is swapped into them.
        self._catalogs = catalogs if catalogs is not None else {}
        self._policies = policies or {}
        self._page_answers: dict[str, PageAnswers] = {}  # by turn id, while its model works
        self._reviews = reviews or {}  # attributed review research, for comparisons
        self._picks = picks or {}  # the specialists' picks, for searches
        self._knowledge = knowledge or {}
        self._retrieval = retrieval if retrieval is not None else {}
        self._page_policy = page_policy
        # Commerce sites' backends: live terms for tools, the cart effect on confirm.
        self._commerce = commerce or {}
        self._storefront = storefront or {}  # shops' published JSON (comparisons)
        self._checkout = checkout
        self._docs = docs or {}  # help sites' pages
        self._returns = returns or {}  # sites that take return requests: their workflows
        self._cart = cart or CartService(sessions)
        # Tools are offered only to a model whose profile says it can call them.
        self._tools = tools if profile.tools else None
        # Visitor preferences: read for every turn with a visitor, written by the memory tools.
        self._memory = memory
        # Which role answers a turn on a site with roles; None: always the single agent.
        self._router = router
        # Work that outlives its turn: records waiting for late usage (_record_late), leases
        # still to be released (_release_later).
        self._pending: set[asyncio.Future[None]] = set()
        # Sessions with an open voice connection in this process (one worker per deployment):
        # a typed turn there would interleave with spoken ones, so it waits (SessionBusy).
        # Sessions with an open voice connection, and which connection: typed turns wait
        # (SessionBusy). Only the connection named here may remove the entry, so a browser
        # reconnecting (new connection, same session) keeps text out while the old one ends.
        self.voice_active: dict[str, str] = {}

    async def aclose(self) -> None:
        """Let late records and lease releases finish, for a bounded time."""
        if self._pending:
            _, late = await asyncio.wait(set(self._pending), timeout=CLOSE_WAIT_S)
            for task in late:
                task.cancel()

    async def handle(
        self,
        request: TurnRequest,
        page: PageContext | None = None,
        *,
        emit: Callable[[TurnEvent], object] | None = None,
        spoken_by: str | None = None,
    ) -> TurnResult:
        """Run one turn. `emit`, if given, receives the turn's events as they happen
        (tool activity, page commands, reply text), ending with TurnDone.

        `spoken_by`: the voice connection that owns the session (`voice_active`) and heard
        this message (the cascade lane). The turn is then answered under the cascade's
        voice rules, on channel "voice". Only the visitor's words are stored here: the cascade
        stores the reply with `voice_append` once played, as far as it was heard. Any other
        caller waits until that connection ends, as a typed turn does."""
        site = self._sites.get(request.site_id)
        if site is None:
            raise UnknownSite(request.site_id)
        scope = _scope(site, request.visitor_id)
        if request.session_id is None:
            session = await self._sessions.create(scope)
            key = session.key
        else:
            key = SessionKey(scope=scope, session_id=request.session_id)
            owner = self.voice_active.get(request.session_id)
            if owner is not None and owner != spoken_by:
                raise SessionBusy(request.session_id)
        # One turn at a time per session, across processes: two turns would interleave their
        # appends. The lease is claimed before the session is read, so the turn starts from
        # everything the previous turn stored, and is held to the end of the turn.
        lease = await self._sessions.claim_turn(key)
        if lease is None:
            raise SessionBusy(key.session_id)
        turn_id = uuid.uuid4().hex[:16]
        try:
            if request.session_id is not None:
                loaded = await self._sessions.get(scope, request.session_id)
                if loaded is None:  # expired between the claim and the read
                    raise UnknownSession(request.session_id)
                session = loaded
            with structlog.contextvars.bound_contextvars(
                turn_id=turn_id, session_id=session.session_id
            ):
                send = emit or _ignore
                send(TurnStarted(turn_id=turn_id, session_id=session.session_id))
                try:
                    result, *_ = await self._run(
                        turn_id, site, session, lease, request, page, send, spoken_by is not None
                    )
                except LeaseLost as lost:
                    # This turn outlived its lease and another took the session: nothing of
                    # it was stored; the visitor may send again.
                    raise SessionBusy(key.session_id) from lost
                send(TurnDone(result=result))
                return result
        finally:
            await self._release(key, lease)

    async def delegated(
        self,
        start: VoiceStart,
        request: DelegationRequest,
        decision: Decision,
        *,
        shop_cart: str | None = None,
        on_ui: Callable[[list[UICommand]], None] | None = None,
    ) -> DelegatedTurn:
        """Run delegated voice work once, on the role or specialist and tier `decision` names.

        The session is read as stored now; nothing is written to it but what a tool writes
        (an offer). `on_ui` gets the page commands of verified results as they come. Raises
        UnknownSession, ModelError or ToolLoopLimit."""
        session = await self._sessions.get(request.scope, request.session_id)
        if session is None:
            raise UnknownSession(request.session_id)
        site, words = start.site, request.visitor_words[: MAX_MESSAGE_CHARS - 700]
        # The note is the front's wording: the worker reads it as a hint beside the words.
        note = f"(Voice assistant's note of the request: {request.task})"
        turn = TurnRequest(
            site_id=site.site_id,
            visitor_id=session.visitor_id,
            session_id=session.session_id,
            message=f"{words}\n\n{note}" if words else note,
            shop_cart=shop_cart,
        )
        # The answer's language is the visitor's choice now (a switch during the call is kept
        # as the session's page), not the language of their words.
        lang = session.page.lang if session.page else start.lang
        work = _Work(request, decision, self._evidence(site, decision, lang), lang)
        turn_id = uuid.uuid4().hex[:16]

        def emit(event: TurnEvent) -> None:
            if on_ui and isinstance(event, UICommands):
                on_ui(event.commands)

        with structlog.contextvars.bound_contextvars(
            turn_id=turn_id, session_id=session.session_id, delegation_id=request.request_id
        ):
            result, tools, calls, tier = await self._run(
                turn_id, site, session, None, turn, None, emit, work=work
            )
        return DelegatedTurn(
            result=result,
            executions=tools.executions if tools else [],
            evidence=work.evidence,
            tier=tier,
            model_calls=calls,
            visitor_said=[words, *(m.content for m in session.messages if m.role == "user")],
        )

    def _backup(self, tier: ModelTier) -> _Engine | None:
        return self._engines["cheap"] if tier == "strong" else self._fallback

    def resting(self) -> list[ModelTier]:
        """The models left alone for now because their provider just failed."""
        return [tier for tier in self._engines if self._is_resting(tier)]

    def _is_resting(self, tier: ModelTier) -> bool:
        return self._resting.get(self._engines[tier].profile.id, 0) > time.monotonic()

    def _may_fall_back(
        self, error: ModelError | ToolLoopLimit, tools: TurnTools | None, streamed: list[str]
    ) -> bool:
        """The turn can start over on another model: the provider failed, the visitor has
        seen none of the answer, and no tool that writes anything (an offer, a return
        request, a preference) has run."""
        if streamed or not _provider_trouble(error):
            return False
        if tools is None or self._tools is None:
            return True
        specs = [self._tools.registry.get(e.name) for e in tools.executions]
        return all(spec is None or spec.authority in ("read", "ui") for spec in specs)

    def _tier(self, wanted: ModelTier) -> ModelTier:
        return "strong" if wanted == "strong" and self._has_strong else "cheap"

    def _evidence(self, site: Site, decision: Decision, lang: Literal["ar", "en"]) -> list[Fact]:
        """The shop's policies a specialist reads before it starts (those the shop has)."""
        book = self._policies.get(site.site_id)
        if book is None or decision.specialist is None:
            return []
        found = [book.get(topic) for topic in decision.specialist.evidence_topics]
        return [
            Fact(
                source="shop_policy",
                evidence_ids=(f"policy:{policy.id}",),
                data={
                    "title": policy.title.get(lang),
                    "sections": {s.h.get(lang): s.p.get(lang) for s in policy.sections},
                },
            )
            for policy in found
            if policy is not None
        ]

    def written_names(self, site_id: str) -> WrittenNames | None:
        """Writes the product names of a spoken reply as the site's catalog has them."""
        catalog = self._catalogs.get(site_id)
        return catalog.written_names if catalog is not None else None

    async def voice_start(
        self,
        request: TurnRequest,
        *,
        wait_s: float = 0.0,
        mode: VoiceExecutionMode | None = None,
    ) -> VoiceStart:
        """The session (created or loaded in the request's scope) and the context a voice
        connection starts with: the same sections, budgets and fencing as a text turn, with
        the voice channel's rules added. `request.message` is ignored. The turn lease is
        waited for up to `wait_s` (a reconnect may meet its own last turn being stored).
        `mode`: this connection's execution mode, instead of the deployment's.
        Raises UnknownSite, UnknownSession, SessionBusy."""
        site = self._sites.get(request.site_id)
        if site is None:
            raise UnknownSite(request.site_id)
        scope = _scope(site, request.visitor_id)
        if request.session_id is None:
            session = await self._sessions.create(scope)
        else:
            loaded = await self._sessions.get(scope, request.session_id)
            if loaded is None:
                raise UnknownSession(request.session_id)
            session = loaded
        request = _without_stale_page(request, session)
        lease = await self._claim(session.key, wait_s)
        if lease is None:
            raise SessionBusy(session.session_id)
        try:
            session, _ = await self._summarizer.compress(session, lease=lease)
            # The page sent with the connection (kept for later turns), else the stored one.
            page, _, _ = await self._page(site, session, request)
        finally:
            await self._release(session.key, lease)
        request = request.model_copy(update={"message": VOICE_INPUT})
        remembered = await self._remembered(session)
        tools = self._turn_tools(site, session, request)
        surface = self.execution.surface(
            tools.specs if tools else [],
            site.specialists,
            mode,
        )
        if surface.delegated and self._fallback is None and self._is_resting("cheap"):
            # The backend would fail every piece of work: the voice model does it itself.
            surface = replace(DIRECT, mode=surface.mode, reason="backend_model_down")
        # A native voice connection keeps one prompt and tool set for its whole life: the
        # single agent's, or, when it delegates everything, the small front's. Roles apply
        # to text turns, cascade turns and delegated work.
        front = surface.direct_tools == frozenset()
        core = self._prompts.front if front else self._prompts.core_for(site)
        sections = self._sections(
            site,
            session,
            request,
            page,
            remembered,
            core,
            tools=tools,
            overlay=self._engines["cheap"].overlay,
        )
        if front:  # the worker reads the page and the preferences itself
            sections = [
                s
                for s in sections
                if s.kind not in ("shopping_state", "page_context", "visitor_preferences")
            ]
        context = assemble(sections, self._engines["cheap"].context.budget)
        rules = [] if front else [self._prompts.voice]
        if surface.delegated:
            rules.append(self._prompts.delegate)
        voice_rules = self._voice_rules(site, "\n\n".join(rule.text for rule in rules))
        if surface.direct_tools is not None:  # the rest is delegated
            tools = self._turn_tools(site, session, request, surface.direct_tools)
        system = self._named(f"{context.system}\n\n{voice_rules}")
        prompt_version = "+".join(
            [self._prompts.version(core, tools=tools is not None), *(r.version for r in rules)]
        )
        self._log_context(f"voice:{session.session_id}", session, prompt_version, system, context)
        offered = list(tools.declarations) if tools else []
        return VoiceStart(
            site=site,
            session=session,
            system=system,
            history=list(context.messages),
            tools=offered,
            prompt_version=prompt_version,
            estimated_tokens=context.estimated_tokens,
            sections=[SectionRecord(**asdict(section)) for section in context.sections],
            lang=chosen_language(site, session, request),
            surface=surface,
        )

    async def voice_page(self, start: VoiceStart, page: PageState) -> str | None:
        """A page the visitor moved to during voice: kept as the session's page, unless it
        is older than the one held (it arrived late). Returns the page as the model reads it
        (the same rendering a typed turn gets), or None when it was not kept."""
        session = await self._sessions.get(start.session.key.scope, start.session.session_id)
        if session is not None and is_stale(page, session.page):
            logger.info("stale page ignored", rev=page.rev)
            return None
        await self._sessions.set_page(start.session.key, page)
        policy, site_id = self._page_policy, start.site.site_id
        shown = render_page(
            page,
            self._catalogs.get(site_id),
            policy.format,
            policy.max_items,
            prices=site_id not in self._commerce,
            recommended=_recent_set(session),
        ).text
        if self.shopping_state and page.checkout:
            shown += "\n" + checkout_line(page.checkout)
        return shown

    async def voice_guides(self, start: VoiceStart, said: Sequence[str]) -> list[GuideChoice]:
        """The store's guides for what the visitor said in this call, newest last. A native
        call reads its instructions once, when it opens, so the session gives it these as it
        goes."""
        guide = self._guides.get(start.site.site_id)
        catalog = self._catalogs.get(start.site.site_id)
        if not (guide and catalog and said and start.surface.direct_tools is None):
            return []
        session = await self._sessions.get(start.session.key.scope, start.session.session_id)
        if session is None:
            return []
        before = [m.content for m in session.messages if m.role == "user" and m.content not in said]
        return _chosen_guides(guide, catalog, session, [*before, *said], session.page)

    def _named(self, system: str) -> str:
        """The system text with each tool named as the model sees it (settings tools.surface)."""
        return self._tools.phrase(system) if self._tools else system

    def _voice_rules(self, site: Site, rules: str) -> str:
        if site.voice and site.voice.style:
            rules += f"\n\nVoice persona\n{site.voice.style}"
        return rules

    async def voice_tools(
        self, start: VoiceStart, message: str, shop_cart: str | None
    ) -> tuple[TurnTools | None, InteractionDispatcher | None]:
        """The tools and dispatcher of one spoken turn, exactly as a text turn gets them:
        the session as stored now, the visitor's words so far (language, memory quotes)."""
        session = await self._sessions.get(start.session.key.scope, start.session.session_id)
        if session is None:
            raise UnknownSession(start.session.session_id)
        request = TurnRequest(
            site_id=start.site.site_id,
            visitor_id=session.visitor_id,
            session_id=session.session_id,
            message=message[:MAX_MESSAGE_CHARS] or VOICE_INPUT,
            shop_cart=shop_cart,
        )
        tools = self._turn_tools(start.site, session, request, start.surface.direct_tools)
        dispatcher = self._dispatcher(start.site, session.page, tools, live_cues=True)
        if dispatcher is not None:  # the voice session calls on_speech
            dispatcher.speech_reported = True
        return tools, dispatcher

    async def card_outcome(
        self, start: VoiceStart, kind: Literal["return", "cart"], card_id: str
    ) -> dict[str, Any] | None:
        """What became of a card this visitor decided, from the stored state; None when it is
        not theirs or nothing was decided. The voice model hears it as a fact: without it, it
        would go on as if the click had not happened."""
        scope = start.session.key.scope
        if kind == "return":
            workflows = self._returns.get(scope.site_id)
            if workflows is None:
                return None
            try:
                state = await workflows.get(scope, card_id)
            except UnknownWorkflow:
                return None
            if state.status == "awaiting_confirmation":
                return None
            said = {"completed": "sent_to_the_shop", "effect_pending": "being_sent_to_the_shop"}
            return {
                "card": "return",
                "status": said.get(state.status, state.status),
                "item": state.case.item if state.case else None,
                "return_id": state.receipt.return_id if state.receipt else None,
                "can_be_undone_here": False,
            }
        session = await self._sessions.get(scope, start.session.session_id)
        offers = session.proposals if session else ()
        offer = next((p for p in offers if p.proposal_id == card_id), None)
        if offer is None or offer.confirmed_with is None or offer.effect in ("pending", "unknown"):
            return None
        return {
            "card": "cart",
            "status": "added_to_the_cart",
            "item": offer.line.name,
            "quantity": offer.line.quantity,
            "can_be_undone_here": False,
        }

    async def voice_append(
        self, key: SessionKey, messages: list[SessionMessage], *, wait_s: float = 30.0
    ) -> bool:
        """Store a finished spoken turn under the session's turn lease, like a text turn.

        A typed turn may hold the lease for a few seconds: wait for it (bounded) rather than
        write beside it. False if the lease never came (the turn is then not stored).
        """
        lease = await self._claim(key, wait_s)
        if lease is None:
            logger.warning("voice turn not stored: session busy", session_id=key.session_id)
            return False
        try:
            await self._sessions.append(key, messages, lease=lease)
        finally:
            await self._release(key, lease)
        return True

    async def remember_recommendation(
        self,
        key: SessionKey,
        turn_id: str,
        product_ids: list[str],
        page: PageState | None,
        *,
        words: str = "",
        calls: Sequence[ToolExecution] = (),
        heard: str = "",
    ) -> None:
        """Keep a turn's recommendation set (its products in the agent's order) as the
        session's latest, so a later "the second one" resolves against it. A turn that
        recommended nothing leaves the earlier set in place. Best effort: a store failure
        costs only that memory, never the turn. The shopping state, when kept, follows in
        the same write from the visitor's `words` and the turn's tool `calls`; then a spoken
        reply recommends the products named in what was `heard` of it, not the first ones
        its search found (those stay when it names none we recognize)."""
        catalog = self._catalogs.get(key.scope.site_id) if self.shopping_state else None
        if catalog and heard:
            product_ids = named_in(heard, calls, catalog, words) or product_ids
        if not product_ids and not (catalog and calls):
            return
        rev = page.rev if page else None

        def put(session: Session) -> Session:
            update: dict[str, object] = {}
            if catalog:
                update["shopping"] = after_turn(
                    session.shopping or ShoppingState(),
                    turn_id=turn_id,
                    words=words,
                    calls=calls,
                    recommended=product_ids,
                    at_message=session.message_count,
                    page_rev=rev,
                    catalog=catalog,
                )
            if not product_ids:
                return session.model_copy(update=update)
            made = RecommendationSet(
                set_id=f"R-{turn_id}",
                product_ids=tuple(product_ids),
                turn_id=turn_id,
                page_rev=rev,
                at_message=session.message_count,
            )
            return session.model_copy(update=update | {"recommendation": made})

        try:
            await self._sessions.update(key, put)
        except (StateUnavailable, UnknownSession) as error:
            logger.warning("recommendation not kept", error=type(error).__name__)

    async def _claim(self, key: SessionKey, wait_s: float) -> str | None:
        """The session's turn lease, waiting up to `wait_s` for a holder to finish."""
        deadline = time.monotonic() + wait_s
        while (lease := await self._sessions.claim_turn(key)) is None:
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(0.25)
        return lease

    async def _release(self, key: SessionKey, lease: str) -> None:
        # Shielded: a turn cancelled by a departed client still frees its session.
        try:
            await asyncio.shield(self._sessions.release_turn(key, lease))
        except StateUnavailable:
            # The visitor's answer does not wait for this; their next message would, for the
            # whole lease time. Retrying is safe: only this turn's own lease is released.
            task = asyncio.ensure_future(self._release_later(key, lease))
            self._pending.add(task)
            task.add_done_callback(self._pending.discard)
        except Exception:
            logger.exception("turn lease not released", session_id=key.session_id)

    async def _release_later(self, key: SessionKey, lease: str) -> None:
        for wait_s in RELEASE_RETRIES_S:
            await asyncio.sleep(wait_s)
            with contextlib.suppress(StateUnavailable):
                await self._sessions.release_turn(key, lease)
                return
        # The lease runs out by itself after the store's lease time.
        logger.warning("turn lease not released", session_id=key.session_id)

    async def record_ui_acks(self, turn_id: str, request: UIAckRequest) -> None:
        """Record the widget's acks for a turn's page commands. Raises UnknownSession."""
        session = await self._scoped(request.site_id, request.visitor_id, request.session_id)
        if waiting := self._page_answers.get(turn_id):
            waiting.receive(session.session_id, request.acks)
        self._record_effects(
            UIAckRecord(
                at=datetime.now(UTC),
                turn_id=turn_id,
                session_id=session.session_id,
                site_id=session.site_id,
                acks=request.acks,
            )
        )

    async def confirm_cart(self, proposal_id: str, request: CartConfirmRequest) -> Confirmation:
        """The visitor clicked confirm on a cart proposal card: apply it once, revalidated.

        Raises UnknownSession when the session is gone or belongs to another site.
        """
        catalog = self._catalogs.get(request.site_id)
        session = await self._scoped(request.site_id, request.visitor_id, request.session_id)
        if catalog is None:
            raise UnknownSession(request.session_id)
        done = await self._cart.confirm(
            catalog,
            session.key,
            proposal_id,
            request.idempotency_key,
            self._commerce.get(request.site_id),
            request.shop_cart,
        )
        line = done.line
        self._record_effects(
            CartEffectRecord(
                at=datetime.now(UTC),
                session_id=session.session_id,
                site_id=session.site_id,
                proposal_id=proposal_id,
                idempotency_key=request.idempotency_key,
                status=done.status,
                sku=line.sku if line else None,
                quantity=line.quantity if line else None,
                unit_price=line.unit_price if line else None,
                detail=done.detail or None,
            )
        )
        return done

    async def _scoped(self, site_id: str, visitor_id: str | None, session_id: str) -> Session:
        """An existing session of this site and visitor (widget calls that follow a turn)."""
        site = self._sites.get(site_id)
        session = await self._sessions.get(_scope(site, visitor_id), session_id) if site else None
        if session is None:
            raise UnknownSession(session_id)
        return session

    async def _run(
        self,
        turn_id: str,
        site: Site,
        session: Session,
        lease: str | None,
        request: TurnRequest,
        page: PageContext | None,
        emit: Callable[[TurnEvent], object],
        spoken: bool = False,
        work: _Work | None = None,
        failed: str | None = None,
    ) -> tuple[TurnResult, TurnTools | None, int, ModelTier]:
        """One turn. With `work` (delegated; no lease) the role is given, not routed, and no
        message is stored. `failed`: this is the second try, on the backup of a model that
        failed so. Returns the result, the tools it used, its model calls and the tier that
        answered."""
        started = time.perf_counter()
        stored_messages = len(session.messages)
        request = _without_stale_page(request, session)
        rendered, page_source = None, "none"
        if page is None:
            page, rendered, page_source = await self._page(site, session, request)
            if request.page is not None:
                # The tools read the page from this session object, loaded before the page
                # was saved: without this they saw the previous turn's page (no comparison
                # open yet, so "previous" was refused).
                session = session.model_copy(update={"page": request.page})
        else:
            page_source = "text"
        summary = None
        specialist = work.decision.specialist if work else None
        if work is None:
            assert lease is not None
            session, summary = await self._summarizer.compress(session, lease=lease)
            if summary and summary.error_kind:
                logger.warning("summary failed", error_kind=summary.error_kind)
            route, role = await self._route(site, session, request.message)
            tier = self._tier(role.model_tier)
        else:
            route, role = Route(work.decision.role.name, "delegated"), work.decision.role
            tier = self._tier(work.decision.tier)
        engine, backup = self._engines[tier], self._backup(tier)
        if backup and not failed and self._is_resting(tier):
            failed = "resting"
        if backup and failed:
            engine, backup, tier = backup, None, "cheap"
        prompt = specialist.prompt if specialist else role.prompt
        core = self._prompts.core_named(prompt) if prompt else self._prompts.core_for(site)
        remembered = await self._remembered(session)
        tools = self._turn_tools(
            site,
            session,
            request,
            specialist.tools if specialist else role.tools,
            said=work.request.visitor_words if work else None,
            max_rounds=specialist.max_tool_rounds if specialist else None,
            profile=engine.profile,
            patience_s=self.execution.tool_timeout_s if work else 0.0,
        )
        dispatcher = self._dispatcher(site, request.page or session.page, tools)
        if dispatcher is not None:
            dispatcher.asked = request.message
        sections = self._sections(
            site,
            session,
            request,
            page,
            remembered,
            core,
            tools=tools,
            overlay=engine.overlay,
            evidence=work.evidence if work else (),
        )
        context = assemble(sections, engine.context.budget)
        system = self._named(context.system)
        prompt_version = self._prompts.version(core, tools=tools is not None)
        if spoken:
            system = f"{system}\n\n{self._voice_rules(site, self._prompts.cascade.text)}"
            prompt_version = f"{prompt_version}+{self._prompts.cascade.version}"
        elif work:
            answer_in = "Arabic" if work.lang == "ar" else "English"
            system = (
                f"{system}\n\n{self._prompts.delegated.text}\n- Write the answer in {answer_in}."
            )
            prompt_version = f"{prompt_version}+{self._prompts.delegated.version}"
        info = engine.model.info
        record = TurnRecord(
            at=datetime.now(UTC),
            turn_id=turn_id,
            request_id=structlog.contextvars.get_contextvars().get("request_id"),
            session_id=session.session_id,
            session_new=request.session_id is None,
            site_id=site.site_id,
            prompt_version=prompt_version,
            prompt_sha=self._prompts.prompt_sha(engine.overlay, core),
            overlay_version=engine.overlay.version if engine.overlay else None,
            context_policy=engine.context.id,
            model_profile=engine.profile.id,
            route=info.route,
            protocol=info.protocol,
            lane=info.lane,
            model_id=info.model_id,
            stored_messages=stored_messages,
            recent_messages=len(context.messages) - 1,
            message_chars=len(request.message),
            text=TurnText(message=request.message),
            summary=SummaryRecord(**asdict(summary)) if summary else None,
            **_context_fields(context),
            **_page_fields(page_source, rendered),
            **self._tool_set_fields(site, tools),
            role=role.name,
            route_source=route.source,
            route_cue=route.cue,
            route_ms=route.model_ms,
            model_tier=tier,
            delegation_id=work.request.request_id if work else None,
            execution_path=work.decision.path if work else None,
            execution_reason=work.decision.reason if work else None,
            escalation=work.decision.escalation if work else None,
            specialist=specialist.name if specialist else None,
            fallback_from=failed,
        )

        text_at: list[float] = []
        streamed: list[str] = []

        def on_text(delta: str) -> None:
            text_at.append(time.perf_counter())
            streamed.append(delta)
            emit(TextDelta(text=delta))
            if dispatcher:  # highlight a product as soon as the reply names it
                _send_ui(emit, dispatcher, dispatcher.on_reply("".join(streamed)))

        self._log_context(turn_id, session, prompt_version, system, context)
        # A typed turn with a browser listening: the model hears what the page did.
        page_answers = None
        if tools and emit is not _ignore and not spoken and work is None:
            page_answers = self._page_answers[turn_id] = PageAnswers(session.session_id)
        if tools:
            _observe(tools, dispatcher, emit, page_answers)
        model_started = time.perf_counter()
        try:
            response = await engine.model.generate(
                system, context.messages, tools=tools, on_text=on_text
            )
        except (ModelError, ToolLoopLimit) as error:
            # Failed calls are measured too: the error rate is a metric, not noise. The
            # session is left as it was, so the visitor can simply send the message again.
            kind = error.kind if isinstance(error, ModelError) else "tool_loop"
            lost = record.model_copy(
                update={
                    "outcome": "error",
                    "error_kind": kind,
                    "turn_ms": _ms_since(started),
                    **_tool_fields(tools, model_started, text_at),
                }
            )
            self._record(lost)
            if _provider_trouble(error):
                self._resting[engine.profile.id] = time.monotonic() + MODEL_REST_S
            if backup and self._may_fall_back(error, tools, streamed):
                logger.warning("model failed, its backup answers", error_kind=kind, tier=tier)
                return await self._run(
                    turn_id, site, session, lease, request, page, emit, spoken, work, kind
                )
            logger.warning("turn failed", error_kind=kind)
            if isinstance(error, ToolLoopLimit) and work is None:
                raise ModelError("malformed", "the model did not stop calling tools") from error
            raise
        finally:
            if self._page_answers.get(turn_id) is page_answers:
                self._page_answers.pop(turn_id, None)

        now = datetime.now(UTC)
        words = kept_words(request.message, tools.executions if tools else ())
        stored = [SessionMessage(role="user", content=words, channel="voice", at=now)]
        if not spoken:
            stored = [
                SessionMessage(role="user", content=words, at=now),
                SessionMessage(role="assistant", content=response.text, at=now),
            ]
        # A spoken reply is stored by its speaker once played (voice_append): as far as the
        # visitor heard it, like a native voice reply.
        if work is None:
            await self._sessions.append(session.key, stored, lease=lease)
        summary_used = any(s.kind == "session_summary" and s.included for s in context.sections)
        result = self._result(
            turn_id, session, response, record.recent_messages, summary_used, core.version, engine
        )
        if tools:
            result.tools = [ToolUse(name=e.name, status=e.status) for e in tools.executions]
        if dispatcher:
            _send_ui(emit, dispatcher, dispatcher.on_reply(response.text, final=True))
            result.ui = list(dispatcher.commands)
            if work is None:
                await self.remember_recommendation(
                    session.key,
                    turn_id,
                    dispatcher.recommended,
                    dispatcher.page,
                    words=words,
                    calls=tools.executions if tools else (),
                )
        completed = _completed(record, response, result, _ms_since(started)).model_copy(
            update=_tool_fields(tools, model_started, text_at)
            | _ui_fields(tools, dispatcher, result)
        )
        if response.usage is None and response.late_usage is not None:
            # The visitor has the reply now; the record follows when the usage arrives.
            task = asyncio.ensure_future(
                self._record_late(completed, response.late_usage, engine.profile)
            )
            self._pending.add(task)
            task.add_done_callback(self._pending.discard)
        else:
            self._record(completed)
        logger.info(
            "turn completed",
            route=result.model.route,
            model_id=result.model.model_id,
            context_tokens=context.estimated_tokens,
            summary_used=summary_used,
            ttft_ms=result.timing.ttft_ms,
            total_ms=result.timing.total_ms,
            output_tokens=result.usage.output_tokens if result.usage else None,
        )
        return result, tools, response.model_calls, tier

    async def _route(self, site: Site, session: Session, message: str) -> tuple[Route, RoleProfile]:
        """The role for this turn. The session keeps it, so a short follow-up continues it;
        it is written only when it changes (one short update)."""
        if self._router is None or not site.roles:
            return Route("general", "single"), ROLES["general"]
        route = await self._router.route(message, ("general", *site.roles), session.role)
        if route.role != session.role:
            role_name = route.role
            await self._sessions.update(
                session.key, lambda s: s.model_copy(update={"role": role_name})
            )
        return route, ROLES[route.role]

    def _turn_tools(
        self,
        site: Site,
        session: Session,
        request: TurnRequest,
        allowed: frozenset[str] | None = None,
        *,
        said: str | None = None,
        max_rounds: int | None = None,
        profile: ModelProfile | None = None,
        patience_s: float = 0.0,
    ) -> TurnTools | None:
        """`said`: the visitor's own words, when the request's message holds more than them."""
        if self._tools is None or (profile is not None and not profile.tools):
            return None
        words = request.message if said is None else said
        catalog, policies = self._catalogs.get(site.site_id), self._policies.get(site.site_id)
        context = ToolContext(
            site_id=site.site_id,
            session=session,
            lang=spoken_language(words or request.message, site.primary_language),
            message=words,
            catalog=catalog,
            policies=policies,
            cart=self._cart,
            retrieval=self._retrieval.get(site.site_id),
            memory=self._visitor_memory(session, words),
            commerce=self._commerce.get(site.site_id),
            shop_cart=request.shop_cart,
            docs=self._docs.get(site.site_id),
            returns=self._returns.get(site.site_id),
            storefront=self._storefront.get(site.site_id),
            checkout=self._checkout,
            orders=site.checkout == "guided",
            reviews=self._reviews.get(site.site_id),
            picks=self._picks.get(site.site_id),
            knowledge=self._knowledge.get(site.site_id),
        )
        tools = self._tools.for_turn(
            context, site_vocab(catalog, policies), allowed, max_rounds, patience_s
        )
        return tools if tools.declarations else None

    async def _remembered(self, session: Session) -> list[Preference]:
        """The visitor's stored preferences that may reach the model on this turn."""
        if self._memory is None or session.visitor_id is None:
            return []
        store, policy = self._memory
        return select(await store.current(session.key.scope), policy)

    def _visitor_memory(self, session: Session, words: str) -> VisitorMemory | None:
        if self._memory is None or session.visitor_id is None:
            return None
        store, policy = self._memory
        return VisitorMemory(store, session.key.scope, policy, session.session_id, words)

    def _dispatcher(
        self,
        site: Site,
        page: PageState | None,
        tools: TurnTools | None,
        *,
        live_cues: bool = False,
    ) -> InteractionDispatcher | None:
        """The turn's InteractionDispatcher, fed by every tool call's verified events."""
        if tools is None:
            return None
        catalog = self._catalogs.get(site.site_id)
        return InteractionDispatcher(
            catalog=catalog, currency=site.currency, page=page, live_cues=live_cues
        )

    def _tool_set_fields(self, site: Site, tools: TurnTools | None) -> dict[str, object]:
        if tools is None or self._tools is None:
            return {}
        vocab = site_vocab(self._catalogs.get(site.site_id), self._policies.get(site.site_id))
        schema = json.dumps([asdict(d) for d in tools.declarations], ensure_ascii=False)
        return {
            "tools_version": self._tools.version(vocab),
            "tool_schema_tokens": estimate_tokens(schema),
        }

    async def _page(
        self, site: Site, session: Session, request: TurnRequest
    ) -> tuple[PageContext | None, RenderedPage | None, str]:
        """The visitor's page: sent with this turn, or the last one the session holds."""
        state, source = request.page, "request"
        if state is not None:
            await self._sessions.set_page(session.key, state)
        else:
            state, source = session.page, "session"
        if state is None:
            return None, None, "none"
        policy = self._page_policy
        rendered = render_page(
            state,
            self._catalogs.get(site.site_id),
            policy.format,
            policy.max_items,
            prices=site.site_id not in self._commerce,  # a synced copy: live terms via tools
            # The shopping state carries it, whether or not there is a page.
            recommended=None if self.shopping_state else _recent_set(session),
        )
        text = PageContext(rendered.text, f"browser:page_state|{policy.format}")
        return text, rendered, source

    def _log_context(
        self,
        turn_id: str,
        session: Session,
        prompt_version: str,
        system: str,
        context: AssembledContext,
    ) -> None:
        """The exact text the model is about to get, when the deployment asks for it."""
        if self._record_context is None:
            return
        policy = self._engines["cheap"].context
        self._record_context(
            ContextRecord(
                at=datetime.now(UTC),
                turn_id=turn_id,
                session_id=session.session_id,
                site_id=session.key.scope.site_id,
                prompt_version=prompt_version,
                context_policy=policy.id,
                budget_tokens=policy.budget.total,
                estimated_tokens=context.estimated_tokens,
                system=system,
                messages=context.messages,
                sections=[SectionRecord(**asdict(section)) for section in context.sections],
            )
        )

    async def _record_late(
        self, record: TurnRecord, late_usage: Awaitable[Usage | None], profile: ModelProfile
    ) -> None:
        usage = await late_usage
        if usage is None:
            update: dict[str, object] = {"usage_missing_reason": "not reported after the reply"}
        else:
            update = {
                "usage_source": "provider_late",
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cached_input_tokens": usage.cached_input_tokens,
                "cost_usd": profile.pricing.cost_usd(usage),
            }
        self._record(record.model_copy(update=update))

    def _sections(
        self,
        site: Site,
        session: Session,
        request: TurnRequest,
        page: PageContext | None,
        remembered: list[Preference],
        core: Fragment,
        *,
        tools: TurnTools | None,
        overlay: Overlay | None = None,
        evidence: Sequence[Fact] = (),
    ) -> list[ContextSection]:
        prompts, summary = self._prompts, session.summary
        sections = [ContextSection("system_policy", "core", core.source, core.text)]
        if overlay:
            sections.append(
                ContextSection("system_policy", "overlay", overlay.source, overlay.text)
            )
        if rules := prompts.tool_rules(core, tools=tools is not None):
            sections.append(ContextSection("system_policy", "tools", rules.source, rules.text))
        # After the core: it narrows the core's language rule to this site and this visitor.
        chosen = chosen_language(site, session, request)
        sections.append(
            ContextSection(
                "system_policy",
                "language",
                f"site:{site.site_id}|lang={chosen}",
                render_language(site, chosen, _names_the_switch(session, request, chosen)),
            )
        )
        guide = self._guides.get(site.site_id)
        site_source = f"site:{site.site_id}|{prompts.site.source}"
        sections.append(
            ContextSection(
                "site_profile",
                "site",
                site_source,
                prompts.render_site(
                    site,
                    tools=tools is not None,
                    offered=[d.name for d in tools.declarations] if tools else (),
                    profile=guide.profile if guide else "",
                ),
            )
        )
        layered = self._engines["cheap"].context.budget.keep_categories
        catalog = self._catalogs.get(site.site_id) if tools else None
        if catalog and (
            categories := department_index(catalog, guide.kinds if guide else ())
            if layered
            else catalog.category_context()
        ):
            sections.append(
                ContextSection(
                    "shop_categories", "categories", f"catalog:{site.site_id}", categories
                )
            )
        if evidence:
            ids = ",".join(i for fact in evidence for i in fact.evidence_ids)
            text = "\n\n".join(_policy_text(fact) for fact in evidence)
            sections.append(ContextSection("evidence", "policy", f"shop:{ids}", text))
        if layered and catalog and guide:
            shown = request.page or session.page
            earlier = [m.content for m in session.messages if m.role == "user"]
            for found, why in _chosen_guides(
                guide, catalog, session, [*earlier, request.message], shown
            ):
                source = f"guide:{site.site_id}/{found.key}|{why}"
                sections.append(ContextSection("store_guide", found.key, source, found.text))
        if remembered:
            sections.append(
                ContextSection(
                    "visitor_preferences", "preferences", "store:preferences", render(remembered)
                )
            )
        if summary:
            sections.append(
                ContextSection("session_summary", "summary", summary.source, summary.text)
            )
        window = self._engines["cheap"].context.recent_max_messages
        recent = session.messages[-window:] if window else ()
        sections.append(
            ContextSection("recent_turns", "recent", "session:messages", messages=tuple(recent))
        )
        if self.shopping_state and (
            kept := render_shopping(session, request.page or session.page, catalog)
        ):
            sections.append(ContextSection("shopping_state", "shopping", "session:shopping", kept))
        if page:
            sections.append(ContextSection("page_context", "page", page.source, page.text))
        sections.append(ContextSection("user_input", "message", "request:message", request.message))
        return sections

    def _result(
        self,
        turn_id: str,
        session: Session,
        response: ModelResponse,
        recent_messages: int,
        summary_used: bool,
        prompt_version: str,
        engine: _Engine,
    ) -> TurnResult:
        info = engine.model.info.model_copy(update={"reported_model": response.reported_model})
        return TurnResult(
            turn_id=turn_id,
            session_id=session.session_id,
            reply=response.text,
            model=info,
            prompt_version=prompt_version,
            recent_messages=recent_messages,
            summary_used=summary_used,
            usage=response.usage,
            cost_usd=engine.profile.pricing.cost_usd(response.usage) if response.usage else None,
            timing=response.timing,
        )


def _provider_trouble(error: ModelError | ToolLoopLimit) -> bool:
    return isinstance(error, ModelError) and (
        error.kind in _PROVIDER_TROUBLE or error.status in (401, 403)
    )


def _policy_text(fact: Fact) -> str:
    sections = "\n".join(f"- {heading}: {text}" for heading, text in fact.data["sections"].items())
    return f"{fact.data['title']}\n{sections}"


def _context_fields(context: AssembledContext) -> dict[str, object]:
    return {
        "token_estimate_method": TOKEN_ESTIMATE_METHOD,
        "estimated_input_tokens": context.estimated_tokens,
        "static_tokens": context.tokens_by_stability["static"],
        "session_tokens": context.tokens_by_stability["per_session"],
        "turn_tokens": context.tokens_by_stability["per_turn"],
        "sections": [SectionRecord(**asdict(section)) for section in context.sections],
    }


def _page_fields(source: str, rendered: RenderedPage | None) -> dict[str, object]:
    if rendered is None:
        return {"page_source": source}
    return {
        "page_source": source,
        "page_format": rendered.format,
        "page_tokens": rendered.tokens,
        "page_bytes": rendered.bytes,
        "page_items": len(rendered.visible_ids),
        "page_ids": rendered.visible_ids,
    }


def _tool_fields(
    tools: TurnTools | None, model_started: float, text_at: list[float]
) -> dict[str, object]:
    """Tool calls and the latency breakdown of a tool turn (see TurnRecord)."""
    if tools is None or not tools.spans:
        return {}
    first_call, last_reply = tools.spans[0][0], tools.spans[-1][1]
    resumed = next((t for t in text_at if t >= last_reply), None)
    return {
        "tool_rounds": tools.rounds,
        "tool_calls": [
            ToolCallRecord(
                round=e.round,
                call_id=e.call_id,
                name=e.name,
                status=e.status,
                args=recorded_args(e.args),
                error=e.error,
                ms=e.ms,
                result_tokens=e.result_tokens,
                retrieval=e.trace,
            )
            for e in tools.executions
        ],
        "tool_decision_ms": _ms(model_started, first_call),
        "tool_exec_ms": round(sum(end - start for start, end in tools.spans) * 1000, 1),
        "model_resume_ms": _ms(last_reply, resumed) if resumed else None,
    }


def _scope(site: Site, visitor_id: str | None) -> Scope:
    """The scope of a call on this site: the tenant comes from the server's own site
    registry, the visitor from the verified token; neither from a request body."""
    return Scope(tenant_id=site.tenant_id, site_id=site.site_id, visitor_id=visitor_id)


def _ignore(event: TurnEvent) -> None:
    return None


def _observe(
    tools: TurnTools,
    dispatcher: InteractionDispatcher | None,
    emit: Callable[[TurnEvent], object],
    answers: PageAnswers | None = None,
) -> None:
    """Stream tool activity, and the page commands each verified result gives; with `answers`,
    the model is told what the page did with the actions it asked for."""
    asked: list[int] = []  # the last call's awaited commands
    tools.on_started.append(lambda call: emit(ToolStarted(name=call.name, call_id=call.id)))

    def finished(execution: ToolExecution) -> None:
        emit(ToolFinished(name=execution.name, call_id=execution.call_id, status=execution.status))
        asked.clear()
        if dispatcher:
            commands = dispatcher.on_events(execution.events)
            first = len(dispatcher.commands) - len(commands)
            if answers:
                asked.extend(first + i for i, c in enumerate(commands) if c.type in CONFIRMED)
            _send_ui(emit, dispatcher, commands, confirm=bool(asked))

    async def page_outcome(_: ToolExecution) -> str | None:
        return await answers.outcome(tuple(asked)) if answers and asked else None

    tools.on_finished.append(finished)
    if answers:
        tools.page_outcome = page_outcome


def _send_ui(
    emit: Callable[[TurnEvent], object],
    dispatcher: InteractionDispatcher,
    commands: list[UICommand],
    *,
    confirm: bool = False,
) -> None:
    if commands:
        seq = len(dispatcher.commands) - len(commands)
        emit(UICommands(seq=seq, commands=commands, confirm=confirm))


def _recent_set(session: Session | None) -> RecentSet | None:
    """The session's recommendation set while it is still the salient one."""
    made = session.recommendation if session else None
    if session is None or made is None:
        return None
    turns_ago = max(0, session.message_count - made.at_message) // 2
    return RecentSet(made.product_ids, turns_ago) if turns_ago <= SALIENT_TURNS else None


def _ui_fields(
    tools: TurnTools | None, dispatcher: InteractionDispatcher | None, result: TurnResult
) -> dict[str, object]:
    """The turn's verified events and the UI commands derived from them (ids only)."""
    if tools is None:
        return {}
    sources = dispatcher.sources if dispatcher else []
    return {
        "events": [event_record(e) for e in tools.events],
        "ui_commands": [
            UICommandRecord(type=c.type, product_ids=command_ids(c), source=source)
            for c, source in zip(result.ui, sources, strict=True)
        ],
    }


def event_record(event: DomainEvent) -> EventRecord:
    match event:
        case ProductsFound():
            return EventRecord(kind=event.kind, product_ids=event.product_ids)
        case ProductViewed() | CartLineProposed():
            return EventRecord(kind=event.kind, product_ids=[event.product_id])
    return EventRecord(kind=event.kind)


def command_ids(command: UICommand) -> list[str]:
    if isinstance(command, (ShowProducts, HighlightProducts)):
        return list(command.product_ids)
    if isinstance(command, (ShowProductPreview, ShowCartProposal)):
        return [command.product_id]
    return []


# How many of the visitor's earlier messages can still say what is being discussed.
_TOPIC_MESSAGES = 4
_POINTS = re.compile(r"(?<!\w)(?:هذا|هذي|هذه|هالجهاز|this|it)(?!\w)", re.IGNORECASE)


def _names_the_switch(session: Session, request: TurnRequest, chosen: Literal["ar", "en"]) -> str:
    """The message, when it is the conversation's first in the other language: told once where
    the language is changed, a visitor is not told again with every message."""
    told = any(m.role == "user" and in_other_language(m.content, chosen) for m in session.messages)
    return "" if told or request.message == VOICE_INPUT else request.message


def _chosen_guides(
    guide: StoreGuide,
    catalog: CatalogService,
    session: Session,
    said: Sequence[str],
    page: PageState | None,
) -> list[GuideChoice]:
    """The store's guides for what is being discussed (StoreGuide.choose); `said` is the
    visitor's messages, this one last."""
    made = session.recommendation

    def section(product_id: str) -> str | None:
        return product.category if (product := catalog.find(product_id)) else None

    recommended = made.product_ids if made else ()
    opened = page.product.id if page and page.product else None
    # "Is this good for travel?" on a product they opened themselves means that one.
    pointed = section(opened) if opened and opened not in recommended else None
    return guide.choose(
        said[-1],
        said[-2 : -_TOPIC_MESSAGES - 2 : -1],
        [
            *(section(i) for i in recommended[:1]),
            section(opened) if opened else None,
            page.category if page else None,
        ],
        {c.slug: c.parent for c in catalog.catalog.categories},
        pointed=pointed if _POINTS.search(said[-1]) else None,
    )


_ARABIC = re.compile(r"[\u0600-\u06FF]")


def _without_stale_page(request: TurnRequest, session: Session) -> TurnRequest:
    """A page read before the one the session holds (a late or replayed snapshot) is
    dropped: the turn sees the session's newer page instead."""
    if request.page is None or not is_stale(request.page, session.page):
        return request
    logger.info("stale page ignored", rev=request.page.rev)
    return request.model_copy(update={"page": None})


def chosen_language(site: Site, session: Session, request: TurnRequest) -> Literal["ar", "en"]:
    """The visitor's language choice: the widget's switch, sent as the page's language;
    the site's own language before any page was sent."""
    state = request.page or session.page
    return state.lang if state else site.primary_language


def spoken_language(message: str, default: Literal["ar", "en"]) -> Literal["ar", "en"]:
    """The language of the visitor's message, for localized fields in tool results."""
    if _ARABIC.search(message):
        return "ar"
    return "en" if re.search(r"[A-Za-z]", message) else default


def _completed(
    record: TurnRecord, response: ModelResponse, result: TurnResult, turn_ms: float
) -> TurnRecord:
    usage = response.usage
    return record.model_copy(
        update={
            "outcome": "ok",
            "usage_source": "provider" if usage else "missing",
            "usage_missing_reason": None if usage or response.late_usage else "not reported",
            "reported_model": response.reported_model,
            "finish_reason": response.finish_reason,
            "input_tokens": usage.input_tokens if usage else None,
            "output_tokens": usage.output_tokens if usage else None,
            "cached_input_tokens": usage.cached_input_tokens if usage else None,
            "cost_usd": result.cost_usd,
            "ttft_ms": response.timing.ttft_ms,
            "generation_ms": response.timing.generation_ms,
            "model_ms": response.timing.total_ms,
            "connect_ms": response.timing.connect_ms,
            "turn_ms": turn_ms,
            "reply_chars": len(response.text),
            "text": record.text and record.text.model_copy(update={"reply": response.text}),
            "model_calls": response.model_calls,
        }
    )


def _ms_since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)


def _ms(start: float, end: float) -> float:
    return round((end - start) * 1000, 1)
