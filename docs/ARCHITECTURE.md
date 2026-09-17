# Architecture — current canonical principles

> This file describes architecture that is currently accepted. Update it when a phase actually changes the system. Do not pre-document speculative future internals as if they already exist.

## Shape
- Modular monolith.
- Hexagonal-lite dependency direction.
- Domain/application own contracts; provider/framework code stays in adapters.
- Composition/bootstrap is the place that chooses concrete adapters.
- Ports exist only at meaningful volatile boundaries.

## Shared application truth
All channels share:
- tenant/site identity
- session/user state and memory policy
- context/retrieval evidence contracts
- tool definitions and ToolRunner
- domain/application services
- authority and effect semantics
- DomainEvents and UICommand dispatching
- observability/cost/eval identifiers

A channel may have its own session/orchestration lifecycle when the protocol demands it. Shared core does not mean “one function for every transport.”

## Channel mental model
```text
TEXT -> text turn orchestration ------------------┐
CASCADE: STT -> text turn orchestration ----------|-> shared application/domain core
NATIVE REALTIME -> realtime session/coordinator --|   tools/state/retrieval/authority/events
HYBRID -> foreground + coordinator/specialists ---┘
```

## Authority
- Read: model may choose, deterministic service executes.
- UI: deterministic dispatcher maps verified events/results to allow-listed UI commands.
- Proposal: service builds exact current terms.
- Consequential effect: explicit validated user event + revalidation + idempotency.
- Payment/order finalization: handoff to authoritative store flow unless a future reviewed requirement changes this.

## State taxonomy
Keep separate:
1. conversation working memory
2. durable user preferences/memory
3. authoritative business/account/order facts
4. workflow state
5. retrieval evidence/context
6. browser/page/UI state
7. tenant/site configuration

## Provider boundaries
Prefer capability-specific boundaries (`TextModelPort`, `RealtimeVoicePort`, `STTPort`, `TTSPort`, `EmbeddingPort`, etc.) rather than one giant GenericLLM abstraction.

## Code layout and dependency direction
One deployable service (a modular monolith), with dependencies pointing inward:

```text
caller -> inbound adapter (HTTP; later realtime/LiveKit)
       -> application (use cases, orchestration)
       -> domain + application-owned ports
       -> outbound adapters (LLM, database, commerce, indexes, external APIs) -> external systems
```

- FastAPI is an inbound adapter, not the architecture. Route handlers parse input, call the application and map errors to HTTP; they hold no business rules.
- External SDKs live only in outbound adapters, behind a port the application owns. A port exists only at a real boundary (a real second implementation, such as a provider plus a fake).
- A folder appears when its first real code does. No empty `domain/`, `application/`, `ports/` or `adapters/outbound/` placeholders, and no catch-all modules (`utils.py`, `helpers.py`, `common.py`, generic `services.py`).
- File names describe one responsibility. A clear 150-line module is better than the same idea split across many small files.

Current tree (P0, foundation only):

```text
src/vagent/
  main.py                    create_app(): the composition point; lifespan
  config/settings.py         typed Settings: the only reader of environment variables
  adapters/inbound/http/
    router.py                composes the endpoint routers, nothing else
    health.py                /health/live, /health/ready
    request_logging.py       request id, one access log line, 500 on unhandled errors
  observability/
    logging.py               structlog JSON setup for app and library loggers
    measurement.py           resource snapshot record for the benchmark ledger
scripts/resource_snapshot.py measures startup time, RSS and CPU of a real server
```

## HTTP routing
- `router.py` only composes routers; each endpoint group has its own module (`health.py` now, `turns.py` in P1).
- Infrastructure endpoints are unversioned: `/health/live` (the process answers HTTP; no work) and `/health/ready` (startup finished; the app accepts traffic). P0 has no external dependencies, so readiness probes nothing outside the process.
- Product APIs live under `/api/v1/...`.

## Runtime and configuration
- `create_app(settings)` builds an isolated app; there is no module-level `app` and no module-level client. Run it with `uvicorn vagent.main:create_app --factory`.
- `create_app()` configures logging, so even the server's first lines are JSON. The `lifespan` context owns startup and shutdown: record readiness, release resources. State lives on `app.state`, not in globals.
- `Settings` (pydantic-settings) reads `VAGENT_*` variables with `__` for nesting (`VAGENT_RUNTIME__ENVIRONMENT`). Groups exist only when a phase needs them.
- Runtime settings (environment, logging, later credentials and workers) are separate from tenant/site configuration (store name, currency, language, policies, voice), which becomes tenant data later. No tenant comes from a global environment variable.

## Observability
- Logs are JSON lines on stderr in every environment (read them in a terminal with `jq`). `structlog` renders them; stdlib loggers (uvicorn, later SDKs) go through the same renderer, so every line has one shape.
- Fields: timestamp, level, logger, event, service, environment, run_id, and for HTTP request_id/method/path/status/duration_ms; `exception` on errors. No secrets, no bodies, no query strings.
- Context such as the request id lives in `structlog.contextvars`: bound once by the request middleware and present on every line written while the request runs (later also turn and session ids).
- Every HTTP request gets a request id (a safe incoming `X-Request-ID` is kept), returned in the response header. If the app fails before responding, the middleware answers 500 with the same header and logs the error once.
- P0 measures the runtime (startup, memory, CPU) into an append-only JSONL ledger. Turn traces, tokens and model cost start in P1 on the same record style.
