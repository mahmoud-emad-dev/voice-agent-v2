"""TurnService: the one place a text turn is executed.

request -> site -> session (created, or loaded by id) -> summary of older messages if due
-> context sections (policy, site profile, summary, recent turns, page, user input)
-> assembled context -> model -> session append -> result, ledger record, log.
Cascade voice will call this service directly; realtime voice gets its own coordinator but
shares the same domain contracts, context rules and measurement records.
"""

import asyncio
import hashlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime

import structlog

from vagent.application.context import (
    TOKEN_ESTIMATE_METHOD,
    AssembledContext,
    ContextBudget,
    ContextSection,
    assemble,
)
from vagent.application.model_profiles import ModelProfile
from vagent.application.page_context import (
    DEFAULT_PAGE_POLICY,
    PagePolicy,
    RenderedPage,
    render_page,
)
from vagent.application.ports import (
    ModelError,
    ModelResponse,
    SessionStore,
    TextModelPort,
    UnknownSession,
)
from vagent.application.prompts import PromptRegistry
from vagent.application.services.catalog import CatalogService
from vagent.application.sessions import Summarizer
from vagent.domain.sessions import Session, SessionMessage
from vagent.domain.sites import Site
from vagent.domain.turns import TurnRequest, TurnResult, Usage
from vagent.observability.measurement import SectionRecord, SummaryRecord, TurnRecord

logger = structlog.stdlib.get_logger("vagent.turns")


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
        page_policy: PagePolicy = DEFAULT_PAGE_POLICY,
    ) -> None:
        self._model = model
        self._sites = sites
        self._prompts = prompts
        self._profile = profile
        self._context = context.fitted_to(profile)
        # Chosen once: an overlay belongs to a model profile, never to a request.
        self._overlay = prompts.overlay_for(profile.id)
        self._sessions = sessions
        self._summarizer = summarizer
        self._record = record
        self._catalogs = catalogs or {}
        self._page_policy = page_policy
        # One process holds the sessions (in-memory store), so a set is enough to keep two
        # turns of one session from interleaving their appends.
        self._running: set[str] = set()
        # Records waiting for usage that arrives after the reply (see _record_late).
        self._pending: set[asyncio.Future[None]] = set()

    async def aclose(self) -> None:
        """Let records still waiting for late usage finish (each wait is bounded)."""
        if self._pending:
            await asyncio.gather(*self._pending, return_exceptions=True)

    async def handle(self, request: TurnRequest, page: PageContext | None = None) -> TurnResult:
        site = self._sites.get(request.site_id)
        if site is None:
            raise UnknownSite(request.site_id)
        session = await self._session(request)
        if session.session_id in self._running:
            raise SessionBusy(session.session_id)
        self._running.add(session.session_id)
        turn_id = uuid.uuid4().hex[:16]
        try:
            with structlog.contextvars.bound_contextvars(
                turn_id=turn_id, session_id=session.session_id
            ):
                return await self._run(turn_id, site, session, request, page)
        finally:
            self._running.discard(session.session_id)

    async def _session(self, request: TurnRequest) -> Session:
        if request.session_id is None:
            return await self._sessions.create(request.site_id)
        session = await self._sessions.get(request.session_id)
        # Another site's session is reported exactly like a missing one.
        if session is None or session.site_id != request.site_id:
            raise UnknownSession(request.session_id)
        return session

    async def _run(
        self,
        turn_id: str,
        site: Site,
        session: Session,
        request: TurnRequest,
        page: PageContext | None,
    ) -> TurnResult:
        started = time.perf_counter()
        stored_messages = len(session.messages)
        rendered, page_source = None, "none"
        if page is None:
            page, rendered, page_source = await self._page(site, session, request)
        else:
            page_source = "text"
        session, summary = await self._summarizer.compress(session)
        if summary and summary.error_kind:
            logger.warning("summary failed", error_kind=summary.error_kind)
        context = assemble(self._sections(site, session, request, page), self._context.budget)
        record = TurnRecord(
            at=datetime.now(UTC),
            turn_id=turn_id,
            request_id=structlog.contextvars.get_contextvars().get("request_id"),
            session_id=session.session_id,
            session_new=request.session_id is None,
            site_id=site.site_id,
            prompt_version=self._prompts.core.version,
            prompt_sha=self._prompts.prompt_sha(self._overlay),
            overlay_version=self._overlay.version if self._overlay else None,
            context_policy=self._context.id,
            model_profile=self._profile.id,
            route=self._model.info.route,
            protocol=self._model.info.protocol,
            lane=self._model.info.lane,
            model_id=self._model.info.model_id,
            stored_messages=stored_messages,
            recent_messages=len(context.messages) - 1,
            message_chars=len(request.message),
            summary=SummaryRecord(**asdict(summary)) if summary else None,
            **_context_fields(context),
            **_page_fields(page_source, rendered),
        )

        try:
            response = await self._model.generate(context.system, context.messages)
        except ModelError as error:
            # Failed calls are measured too: the error rate is a metric, not noise. The
            # session is left as it was, so the visitor can simply send the message again.
            failed = record.model_copy(
                update={"outcome": "error", "error_kind": error.kind, "turn_ms": _ms_since(started)}
            )
            self._record(failed)
            logger.warning("turn failed", error_kind=error.kind, status=error.status)
            raise

        now = datetime.now(UTC)
        await self._sessions.append(
            session.session_id,
            [
                SessionMessage(role="user", content=request.message, at=now),
                SessionMessage(role="assistant", content=response.text, at=now),
            ],
        )
        summary_used = any(s.kind == "session_summary" and s.included for s in context.sections)
        result = self._result(turn_id, session, response, record.recent_messages, summary_used)
        completed = _completed(record, response, result, _ms_since(started))
        if response.usage is None and response.late_usage is not None:
            # The visitor has the reply now; the record follows when the usage arrives.
            task = asyncio.ensure_future(self._record_late(completed, response.late_usage))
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
        return result

    async def _page(
        self, site: Site, session: Session, request: TurnRequest
    ) -> tuple[PageContext | None, RenderedPage | None, str]:
        """The visitor's page: sent with this turn, or the last one the session holds."""
        state, source = request.page, "request"
        if state is not None:
            await self._sessions.set_page(session.session_id, state)
        else:
            state, source = session.page, "session"
        if state is None:
            return None, None, "none"
        policy = self._page_policy
        rendered = render_page(
            state, self._catalogs.get(site.site_id), policy.format, policy.max_items
        )
        text = PageContext(rendered.text, f"browser:page_state|{policy.format}")
        return text, rendered, source

    async def _record_late(self, record: TurnRecord, late_usage: Awaitable[Usage | None]) -> None:
        usage = await late_usage
        if usage is None:
            update: dict[str, object] = {"usage_missing_reason": "not reported after the reply"}
        else:
            update = {
                "usage_source": "provider_late",
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cached_input_tokens": usage.cached_input_tokens,
                "cost_usd": self._profile.pricing.cost_usd(usage),
            }
        self._record(record.model_copy(update=update))

    def _sections(
        self, site: Site, session: Session, request: TurnRequest, page: PageContext | None
    ) -> list[ContextSection]:
        prompts, overlay, summary = self._prompts, self._overlay, session.summary
        sections = [ContextSection("system_policy", "core", prompts.core.source, prompts.core.text)]
        if overlay:
            sections.append(
                ContextSection("system_policy", "overlay", overlay.source, overlay.text)
            )
        site_source = f"site:{site.site_id}|{prompts.site.source}"
        sections.append(
            ContextSection("site_profile", "site", site_source, prompts.render_site(site))
        )
        if summary:
            sections.append(
                ContextSection("session_summary", "summary", summary.source, summary.text)
            )
        window = self._context.recent_max_messages
        recent = session.messages[-window:] if window else ()
        sections.append(
            ContextSection("recent_turns", "recent", "session:messages", messages=tuple(recent))
        )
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
    ) -> TurnResult:
        info = self._model.info.model_copy(update={"reported_model": response.reported_model})
        return TurnResult(
            turn_id=turn_id,
            session_id=session.session_id,
            reply=response.text,
            model=info,
            prompt_version=self._prompts.core.version,
            recent_messages=recent_messages,
            summary_used=summary_used,
            usage=response.usage,
            cost_usd=self._profile.pricing.cost_usd(response.usage) if response.usage else None,
            timing=response.timing,
        )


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
        }
    )


def _ms_since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 1)
