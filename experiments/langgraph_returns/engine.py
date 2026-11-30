"""Return-request workflows as a LangGraph graph with a PostgreSQL checkpointer.

The same business steps as the plain engine (application/returns.py), orchestrated by a
graph: validate -> propose (interrupt: waits for the visitor's click) -> revalidate ->
effect. One thread per workflow (thread_id = workflow id), checkpointed after every step
(durability "sync"), so a restart resumes from the last finished step.

What LangGraph does not give, added here:
- one runner per workflow: a session advisory lock (pg_try_advisory_lock) held for the
  whole run. Two clicks racing would otherwise both resume the interrupt and both send.
  The lock lives with the connection, so a process that dies releases it at once.
- scope: the checkpoint tables have no tenant columns and no row-level security; the
  workflow's scope is kept in its state and checked before any read or resume.
- a finished thread is never invoked again: its state is answered as it is.
- recovery: a thread whose next step is still `effect` and whose lock is free was left by
  a crash; invoking it again re-runs `effect`, which first asks the shop for a return with
  this workflow's reference, so a return that landed is never sent twice.

- no tracing: langchain-core sends every step's state (the order proof among it) to
  LangSmith as soon as a LANGSMITH_TRACING variable is set anywhere in the process; every
  run here is wrapped in `tracing_context(enabled=False)`, which that check reads first.

The checkpoint tables are created by `AsyncPostgresSaver.setup()`, run by the operator as
the schema owner (like a migration), never by the service role.
"""

import contextlib
import operator
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, TypedDict, cast

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from vagent.application import returns
from vagent.application.returns import ReturnsDesk
from vagent.domain.commerce import CommerceError, EffectOutcomeUnknown
from vagent.domain.sessions import Scope
from vagent.domain.workflows import (
    RejectReason,
    ReturnCase,
    ReturnRequest,
    UnknownWorkflow,
    UserEvent,
    WorkflowState,
    WorkflowStatus,
)


class _State(TypedDict, total=False):
    """The checkpointed state: plain JSON values only (the serializer's safe subset)."""

    workflow_id: str
    tenant_id: str
    site_id: str
    visitor_id: str
    session_id: str | None
    status: WorkflowStatus
    request: dict[str, Any]
    case: dict[str, Any] | None
    reason: str | None
    receipt: dict[str, Any] | None
    confirm_key: str | None
    created_at: str
    expires_at: str
    history: Annotated[list[str], operator.add]


class _Unsettled(Exception):
    """The effect's outcome is not known yet (no answer, or the shop cannot be read): the
    run stops with `effect` still next; recovery or the next click runs it again."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


class LangGraphReturnWorkflows:
    def __init__(
        self,
        saver: AsyncPostgresSaver,
        engine: AsyncEngine,
        desks: Mapping[str, ReturnsDesk],
        *,
        ttl: timedelta = timedelta(minutes=15),
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._engine = engine  # the application's pool: only for the advisory locks
        self._desks = desks
        self._ttl = ttl
        self._clock = clock
        self._graph = self._build().compile(checkpointer=saver)
        self._saver = saver

    # ---- the graph --------------------------------------------------------------------

    def _build(self) -> StateGraph[_State]:
        graph = StateGraph(_State)
        graph.add_node("validate", self._validate)
        graph.add_node("propose", self._propose)
        graph.add_node("revalidate", self._revalidate)
        graph.add_node("effect", self._effect)
        graph.add_edge(START, "validate")
        graph.add_conditional_edges("validate", _next_if("awaiting_confirmation", "propose"))
        graph.add_conditional_edges("propose", _next_if("awaiting_confirmation", "revalidate"))
        graph.add_conditional_edges("revalidate", _after_revalidate)
        graph.add_edge("effect", END)
        return graph

    async def _validate(self, state: _State) -> _State:
        found = await self._check(state)
        if isinstance(found, str):
            return _moved("rejected", reason=found)
        return _moved("awaiting_confirmation", case=found.model_dump(mode="json"))

    async def _propose(self, state: _State) -> _State:
        # Raises on the first run (the thread waits here); on resume returns the click.
        event = UserEvent.model_validate(interrupt({"case": state.get("case")}))
        if self._clock() >= datetime.fromisoformat(state["expires_at"]):
            return _moved("expired")
        if event.type == "cancel":
            return _moved("cancelled")
        # Still awaiting: the edge goes on to revalidate. No status change, no history.
        return {"confirm_key": event.key}

    async def _revalidate(self, state: _State) -> _State:
        found = await self._check(state)
        if found == "shop_unavailable":
            return {"reason": found}  # nothing decided: back to waiting for a click
        if isinstance(found, str):
            return _moved("rejected", reason=found)
        return _moved("effect_pending", case=found.model_dump(mode="json"), reason=None)

    async def _effect(self, state: _State) -> _State:
        """Re-run after a crash or a lost answer: asks the shop for this workflow's return
        first, so whatever already landed is reconciled, never sent again."""
        shop = self._desk(state["site_id"]).shop
        request = ReturnRequest.model_validate(state["request"])
        try:
            receipt = await returns.find(shop, request, state["workflow_id"])
        except CommerceError as error:
            raise _Unsettled(error.kind) from error
        if receipt is None:
            found = await self._check(state)
            if found == "shop_unavailable":
                raise _Unsettled(found)
            if isinstance(found, str):
                return _moved("rejected", reason=found)
            try:
                receipt = await returns.send(shop, found, request, state["workflow_id"])
            except CommerceError as error:
                return _moved("failed", reason=error.kind)
            except EffectOutcomeUnknown as error:
                raise _Unsettled("no answer") from error
        return _moved("completed", receipt=receipt.model_dump(mode="json"))

    async def _check(self, state: _State) -> ReturnCase | RejectReason:
        desk = self._desk(state["site_id"])
        request = ReturnRequest.model_validate(state["request"])
        return await returns.check(desk.shop, request, desk.window, self._clock())

    # ---- the port -----------------------------------------------------------------------

    async def check(self, scope: Scope, request: ReturnRequest) -> ReturnCase | RejectReason:
        desk = self._desk(scope.site_id)
        return await returns.check(desk.shop, request, desk.window, self._clock())

    async def start(
        self, scope: Scope, session_id: str | None, request: ReturnRequest
    ) -> WorkflowState:
        if scope.visitor_id is None:
            raise ValueError("a return request belongs to a visitor")
        self._desk(scope.site_id)
        now = self._clock()
        workflow_id = str(uuid.uuid4())
        first: _State = {
            "workflow_id": workflow_id,
            "tenant_id": scope.tenant_id,
            "site_id": scope.site_id,
            "visitor_id": scope.visitor_id,
            "session_id": session_id,
            "request": request.model_dump(mode="json"),
            "case": None,
            "reason": None,
            "receipt": None,
            "confirm_key": None,
            "created_at": now.isoformat(),
            "expires_at": (now + self._ttl).isoformat(),
            "history": [],
        }
        await self._invoke(first, scope, workflow_id)
        return await self.get(scope, workflow_id)

    async def get(self, scope: Scope, workflow_id: str) -> WorkflowState:
        values, _ = await self._read(scope, workflow_id)
        return _view(values)

    async def resume(self, scope: Scope, workflow_id: str, event: UserEvent) -> WorkflowState:
        values, step = await self._read(scope, workflow_id)
        if not step:
            return _view(values)  # finished: never run again
        async with self._lock(workflow_id) as held:
            if not held:
                view = _view(values)
                return view.model_copy(update={"busy": view.status == "awaiting_confirmation"})
            values, step = await self._read(scope, workflow_id)  # as of holding the lock
            if not step:
                return _view(values)
            # Waiting for the click: answer it. Anything else (a step left by a crash):
            # run it on, the way recovery does.
            go: Command[Any] | None = (
                Command(resume=event.model_dump()) if step == ("propose",) else None
            )
            await self._run(scope, workflow_id, go)
        return await self.get(scope, workflow_id)

    async def recover(self, scope: Scope) -> list[WorkflowState]:
        site = Scope(tenant_id=scope.tenant_id, site_id=scope.site_id)
        seen: set[str] = set()
        moved = []
        # Newest checkpoint first: the first one of a thread is its current one.
        async for saved in self._saver.alist(None, filter={"site_id": site.site_id}):
            thread = str(saved.config["configurable"]["thread_id"])
            if thread in seen:
                continue
            seen.add(thread)
            if saved.metadata.get("tenant_id") != site.tenant_id:
                continue
            _, step = await self._read(site, thread)
            if step != ("effect",):
                continue
            async with self._lock(thread) as held:
                if not held:
                    continue  # a live run holds it
                await self._run(site, thread, None)
            moved.append(await self.get(site, thread))
        return moved

    # ---- plumbing -----------------------------------------------------------------------

    async def _run(self, scope: Scope, workflow_id: str, go: Command[Any] | None) -> None:
        # _Unsettled: stays effect_pending with `effect` next, for recovery or the next click.
        with contextlib.suppress(_Unsettled):
            await self._invoke(go, scope, workflow_id)

    async def _invoke(self, go: Any, scope: Scope, workflow_id: str) -> None:
        with tracing_context(enabled=False):  # see the module docstring: no tracing
            await self._graph.ainvoke(go, _config(scope, workflow_id), durability="sync")

    async def _read(self, scope: Scope, workflow_id: str) -> tuple[_State, tuple[str, ...]]:
        snapshot = await self._graph.aget_state({"configurable": {"thread_id": workflow_id}})
        values = cast(_State, snapshot.values)
        if not values or not _owned(values, scope):
            raise UnknownWorkflow(workflow_id)
        return values, tuple(snapshot.next)

    @asynccontextmanager
    async def _lock(self, workflow_id: str) -> AsyncIterator[bool]:
        key = {"k": f"workflow:{workflow_id}"}
        async with self._engine.connect() as db:
            held = bool(
                await db.scalar(text("SELECT pg_try_advisory_lock(hashtextextended(:k, 0))"), key)
            )
            try:
                yield held
            finally:
                if held:
                    await db.execute(
                        text("SELECT pg_advisory_unlock(hashtextextended(:k, 0))"), key
                    )
                await db.commit()

    def _desk(self, site_id: str) -> ReturnsDesk:
        desk = self._desks.get(site_id)
        if desk is None:
            raise ValueError(f"site {site_id} takes no return requests")
        return desk


def _config(scope: Scope, workflow_id: str) -> Any:
    # String values in `configurable` are copied into each checkpoint's metadata: recovery
    # finds a site's threads by them.
    return {
        "configurable": {
            "thread_id": workflow_id,
            "tenant_id": scope.tenant_id,
            "site_id": scope.site_id,
        }
    }


def _moved(status: WorkflowStatus, **values: Any) -> _State:
    return {"status": status, "history": [status], **values}  # type: ignore[typeddict-item]


def _next_if(status: WorkflowStatus, node: str) -> Callable[[_State], str]:
    def route(state: _State) -> str:
        return node if state.get("status") == status else END

    return route


def _after_revalidate(state: _State) -> str:
    status = state.get("status")
    if status == "effect_pending":
        return "effect"
    return "propose" if status == "awaiting_confirmation" else END


def _owned(values: _State, scope: Scope) -> bool:
    return (
        values.get("tenant_id") == scope.tenant_id
        and values.get("site_id") == scope.site_id
        and (scope.visitor_id is None or values.get("visitor_id") == scope.visitor_id)
    )


def _view(values: _State) -> WorkflowState:
    return WorkflowState(
        workflow_id=values["workflow_id"],
        scope=Scope(
            tenant_id=values["tenant_id"],
            site_id=values["site_id"],
            visitor_id=values["visitor_id"],
        ),
        session_id=values.get("session_id"),
        status=values["status"],
        request=ReturnRequest.model_validate(values["request"]),
        case=ReturnCase.model_validate(values["case"]) if values.get("case") else None,
        reason=values.get("reason"),
        receipt=values.get("receipt"),
        history=tuple(values.get("history", ())),
        created_at=datetime.fromisoformat(values["created_at"]),
        expires_at=datetime.fromisoformat(values["expires_at"]),
    )


async def open_saver(conninfo: str, max_size: int = 2) -> AsyncPostgresSaver:
    """A checkpointer on its own small pool (psycopg, as LangGraph requires). These are
    connections on top of the application's pool: count them in the role's limit."""
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    pool: AsyncConnectionPool[Any] = AsyncConnectionPool(
        conninfo,
        min_size=1,
        max_size=max_size,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    await pool.open()
    return AsyncPostgresSaver(pool)
