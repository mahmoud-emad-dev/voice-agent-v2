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

`TextModelPort` exists since P1. Adapters are written per API protocol (OpenAI-compatible Chat Completions now), not per provider or model; provider and model id are settings. Adapters stream so latency is measured on every call, raise typed `ModelError`s, and never retry on their own. `tests/test_architecture.py` checks that domain and application never import adapters, settings or HTTP libraries.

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

Current tree (P1, first text turn):

```text
src/vagent/
  main.py                    create_app(): app factory and lifespan (builds the model and the turn service)
  bootstrap.py               composition: picks the model adapter, loads sites, builds TurnService
  sites.toml                 the demo site (name and kind); sites move to a database later
  config/settings.py         typed Settings: the only reader of environment variables
  domain/
    turns.py                 Message, TurnRequest, TurnResult, Usage, ModelTiming, ModelInfo
    sites.py                 Site
  application/
    ports.py                 TextModelPort, ModelResponse, ModelError
    turn_service.py          TurnService, Prompt, HistoryPolicy, Pricing
  prompts/base_v1.md         the versioned system prompt
  adapters/inbound/http/
    router.py                composes the endpoint routers, nothing else
    health.py                /health/live, /health/ready
    turns.py                 POST /api/v1/turns
    request_logging.py       request id, one access log line, 500 on unhandled errors
  adapters/outbound/llm/
    openai_chat.py           OpenAI-compatible Chat Completions, streaming
    gemini_live.py           a Gemini Live model answering text turns (temporary text use)
    fake.py                  deterministic model for tests and development
  observability/
    logging.py               structlog JSON setup for app and library loggers
    measurement.py           resource snapshot and turn records for the JSONL ledgers
evals/                       golden cases, deterministic checks, judge rubric, Promptfoo config
clients/chat/                a minimal chat page for manual testing (talks only to the HTTP API)
scripts/resource_snapshot.py measures startup time, RSS and CPU of a real server
```

## Text turn
```text
POST /api/v1/turns {site_id, message, history[]}
  -> turns.py (parse, map errors) -> TurnService.handle
     -> site lookup (404 if unknown) -> prompt file + bounded history
     -> TextModelPort.generate (streaming adapter) -> TurnResult
     -> one TurnRecord in the turn ledger, one log line
```
- The client holds the conversation in P1 and sends it with each turn; the history policy keeps the last N messages within a character budget, starting with a user message.
- Model failures become a typed `ModelError`; the route maps a timeout to 504, a rate limit to 503 and other model failures to 502, each with a stable code. Nothing retries silently.
- The model is chosen by settings (`VAGENT_MODEL__*`: protocol, provider, model id, base URL, key, list prices). The fake model is allowed only in development.
- Each model has a lane: `text` for text models, `live` for a realtime voice model answering text turns. The lane is in every turn record so the two are never mixed in one comparison. The Live adapter opens one session per turn and returns the model's transcript; the realtime voice channel will have its own session design.

## HTTP routing
- `router.py` only composes routers; each endpoint group has its own module (`health.py`, `turns.py`).
- Infrastructure endpoints are unversioned: `/health/live` (the process answers HTTP; no work) and `/health/ready` (startup finished; the app accepts traffic). P0 has no external dependencies, so readiness probes nothing outside the process.
- Product APIs live under `/api/v1/...`. Cross-origin browser calls are allowed only from the origins in `VAGENT_HTTP__CORS_ORIGINS`.

## Runtime and configuration
- `create_app(settings)` builds an isolated app; there is no module-level `app` and no module-level client. Run it with `uvicorn vagent.main:create_app --factory`.
- `create_app()` configures logging, so even the server's first lines are JSON. The `lifespan` context owns startup and shutdown: record readiness, release resources. State lives on `app.state`, not in globals.
- `Settings` (pydantic-settings) reads `VAGENT_*` variables with `__` for nesting (`VAGENT_RUNTIME__ENVIRONMENT`). Groups exist only when a phase needs them: runtime, http, observability, model, turns. The model key is a `SecretStr`.
- Runtime settings (environment, logging, later credentials and workers) are separate from tenant/site configuration (store name, currency, language, policies, voice), which becomes tenant data later. No tenant comes from a global environment variable.

## Observability
- Logs are JSON lines on stderr in every environment (read them in a terminal with `jq`). `structlog` renders them; stdlib loggers (uvicorn, later SDKs) go through the same renderer, so every line has one shape.
- Fields: timestamp, level, logger, event, service, environment, run_id, and for HTTP request_id/method/path/status/duration_ms; `exception` on errors. No secrets, no bodies, no query strings.
- Context such as the request id lives in `structlog.contextvars`: bound once by the request middleware and present on every line written while the request runs (later also turn and session ids).
- Every HTTP request gets a request id (a safe incoming `X-Request-ID` is kept), returned in the response header. If the app fails before responding, the middleware answers 500 with the same header and logs the error once.
- P0 measures the runtime (startup, memory, CPU) into an append-only JSONL ledger. From P1 every turn appends a `TurnRecord` to the turn ledger: ids (turn, request, site), prompt version and hash, model identity, history counts, reported tokens, cost at list price, time to first token, generation and total time, outcome and error kind. No message text.
- Turn logs carry `turn_id` through `structlog.contextvars`, next to the request id.
