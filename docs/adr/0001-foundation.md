# ADR 0001: Service foundation (P0)

- Status: accepted
- Date: 2026-09-17

## Context
P0 builds the smallest production-shaped service that later phases can grow without rework: reproducible toolchain, typed configuration, a runnable HTTP service, structured logs and a measurement record. No model call exists yet, so anything shaped around one would be speculation.

## Decisions
1. **Modular monolith, hexagonal-lite direction.** One deployable service. Dependencies point inward: inbound adapters (HTTP now, realtime later) call the application; the application owns ports; outbound adapters (LLM, database, commerce, indexes) implement them. FastAPI is an inbound adapter; routes hold no business rules.
2. **Adapter convention.** Inbound code lives in `adapters/inbound/<channel>/`, outbound code in `adapters/outbound/<system>/`. `router.py` only composes endpoint routers. Health endpoints are unversioned; product APIs live under `/api/v1`.
3. **No empty layers.** A folder exists when its first real code does. P0 has no `domain/`, `application/`, `ports/` or `adapters/outbound/`, and no catch-all module.
4. **One Settings boundary.** `pydantic-settings` reads `VAGENT_*` variables (`__` for nesting) and nothing else reads the environment. Only groups the phase needs exist (runtime, observability). Host and port belong to uvicorn's command line, not to Settings, so the listen address has one source. Runtime settings never carry tenant/site configuration.
5. **App factory and lifespan.** `create_app(settings)` builds an isolated app and configures logging (uvicorn calls the factory before its first log line); the lifespan sets readiness and clears it on shutdown. There is no module-level app or client.
6. **Composition root without `bootstrap.py` for now.** `create_app()` is the composition point while there is nothing to wire. `bootstrap.py` arrives in P1 with the first port, its adapters and the turn service.
7. **Structured logging and runtime measurement in P0.** `structlog` renders JSON lines to stderr in every environment; stdlib loggers (uvicorn, later SDKs) go through the same formatter, so there is one line shape. Request context lives in `structlog.contextvars`, bound by a pure ASGI middleware so it reaches the handler's logs. There is no human-readable mode: a terminal reads the JSON through `jq`. A resource snapshot script records startup time, idle memory and CPU as append-only JSONL.
8. **Turn traces and model cost are deferred to P1**, where the first model call gives them real data. The ledger record carries `schema_version` and `kind` so those records can join it.
9. **The dependency-direction (import) test is deferred** until there are real boundaries to protect (P1). Today it would only test folders that do not exist.

## Consequences
- The codebase stays small and every file has a present job; P1 adds `bootstrap.py`, the first port and its adapters in the places named above.
- The earlier P0 candidate list (composition root module, dependency-direction test, turn trace, cost function) is intentionally not built here; each lands in P1 with the code it serves.
- Measurement ledgers are machine-specific and stay out of the repository. Each record names the commit SHA and that commit's time, so a ledger can be compared against history.
- An unhandled error before the response starts is answered by the request middleware itself: a JSON 500 with `X-Request-ID`, logged once with its traceback. An error after the response has started can only close the connection.
