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

The matrix, with every source of a page or shop change and what checks it, is in [AUTHORITY.md](AUTHORITY.md).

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

`TextModelPort` exists since P1. Adapters are written per API protocol (OpenAI-compatible Chat Completions, Gemini Live), not per provider or model; provider and model id are settings. Adapters stream so latency is measured on every call, raise typed `ModelError`s, and never retry on their own. `tests/test_architecture.py` checks that domain and application never import adapters, settings or HTTP libraries.

Since P2 each configured model is described by a `ModelProfile` (identity, context window, output limit and kind, streaming, reasoning effort, verified prompt caching, list price; tool and schema flags still off). The application reads capabilities and prices from it; request shapes, roles and error codes stay in the adapters. One contract test matrix (`tests/test_model_contract.py`) runs the same promises over every real adapter.

| | OpenAI-compatible chat | Gemini Live (temporary text use) |
|---|---|---|
| system text | a `system` message first | `systemInstruction` in the session setup |
| conversation roles | `user` / `assistant` | `user` / `model` turns in `clientContent` |
| reply | streamed text deltas | the model's transcript of its own audio |
| output limit counts | text (and reasoning) tokens | audio tokens (~25 per second of speech) and thinking |
| usage | last chunk (`stream_options`) | with `turnComplete`, after playback time (`usage_wait_s`) |
| errors | HTTP status, or an `error` object inside the stream | WebSocket close codes (1007, 1008, 1011) |
| prompt caching | not observed on our prompts (`unknown`) | not observed (`unknown`) |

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

Current tree (P2, context, sessions, model profiles):

```text
src/vagent/
  main.py                    create_app(): app factory and lifespan (builds the models and the turn service)
  bootstrap.py               composition: picks the model adapters, builds profiles, store and TurnService
  sites.toml                 two demo site profiles; sites move to a database later
  config/settings.py         typed Settings: the only reader of environment variables
  domain/
    turns.py                 Message, TurnRequest, TurnResult, Usage, ModelTiming, ModelInfo
    sessions.py              Session, SessionMessage, SessionSummary
    sites.py                 Site (the site profile)
  application/
    ports.py                 TextModelPort, ModelResponse, ModelError, SessionStore
    turn_service.py          TurnService, ContextPolicy, PageContext
    context.py               context sections, trust, token estimate, budgets, assembly
    prompts.py               PromptRegistry, prompt fragments, model overlays
    sessions.py              summary policy and Summarizer
    model_profiles.py        ModelProfile, Pricing
  prompts/                   base_v2 (behaviour contract), site_v2, summary_v2, overlays.toml (empty);
                             earlier versions kept to reproduce earlier runs
  adapters/inbound/http/
    router.py                composes the endpoint routers, nothing else
    health.py                /health/live, /health/ready
    turns.py                 POST /api/v1/turns
    request_logging.py       request id, one access log line, 500 on unhandled errors
  adapters/outbound/llm/
    openai_chat.py           OpenAI-compatible Chat Completions, streaming
    gemini_live.py           a Gemini Live model answering text turns (temporary text use)
    fake.py                  deterministic model for tests and development
  adapters/outbound/session/
    memory.py                in-memory session store (idle expiry, cap)
  observability/
    logging.py               structlog JSON setup for app and library loggers
    measurement.py           resource snapshot and turn records for the JSONL ledgers
evals/                       golden cases v0 and v1, deterministic checks, judge rubrics, Promptfoo configs
clients/chat/                a minimal chat page for manual testing (talks only to the HTTP API)
scripts/resource_snapshot.py measures startup time, RSS and CPU of a real server
```

## Text turn
```text
POST /api/v1/turns {session_id?, message}   Authorization: Bearer <visitor token>
  -> visitor.py (verify the token: tenant, site, visitor; 401 invalid_token)
  -> turns.py (parse, map errors) -> TurnService.handle
     -> site lookup (404 unknown_site)
     -> session: create (first turn) or load by id (404 unknown_session; 409 session_busy)
     -> summary of older messages, if due (Summarizer, its own model call)
     -> context sections -> assemble (order, trust, estimated tokens, budgets, trimming)
     -> TextModelPort.generate(system text, messages) (streaming adapter)
     -> SessionStore.append(user message, reply) -> TurnResult with session_id
     -> one TurnRecord with the context composition, one log line
```
- The server holds the conversation; the client sends only the session id it was given and the new message. A failed model call leaves the session unchanged, so the visitor can send the message again.
- Model failures become a typed `ModelError`; the route maps a timeout to 504, a rate limit to 503 and other model failures to 502, each with a stable code. Nothing retries silently.
- The model is chosen by settings (`VAGENT_MODEL__*`: protocol, provider, model id, base URL, key, context window, list prices); an optional summary model by `VAGENT_SUMMARY_MODEL__*`. With a live-lane turn model the summary model is a text model (D-035). The fake model is allowed only in development.
- Each model has a lane: `text` for text models, `live` for a realtime voice model answering text turns. The lane is in every turn record so the two are never mixed in one comparison. The Live adapter opens one session per turn and returns the model's transcript; the realtime voice channel will have its own session design.

## Tools and page effects (P3)
```text
TurnService -> TurnTools (declarations offered to this site, per turn)
  -> TextModelPort.generate(..., tools=TurnTools, on_text=...)
     adapter round: model -> tool calls -> TurnTools(calls) -> ToolReply[] -> model, until text
       (OpenAI-compatible: a new request with the assistant's calls and tool messages;
        Gemini Live: toolCall / toolResponse on the same session, BLOCKING functions)
  TurnTools: known tool, site data present, args validated (Pydantic, site vocabularies),
             duplicates answered from the turn cache, per-call timeout, bounded rounds
  -> ToolOutput {compact typed result for the model, verified DomainEvents}
  -> InteractionDispatcher: events -> allow-listed UICommands; reply names -> highlight
  -> SSE stream: turn_started, tool_started/finished, ui_commands, text deltas, done
  -> widget: executes commands through the host page API, acks each one
```
- **Tools** are typed specs (`application/tools`): name, model-facing description, argument model, authority class (read or proposal), group, required site data, handler. Arguments with a site vocabulary (categories, uses, policy topics) become enums in the declaration, so the schema differs per site and its hash is recorded as `tools_version`. Results are small objects for the model (ids, names, prices, stock), never page or database shapes.
- **Rounds:** at most 3 tool rounds per turn; calls beyond them are answered `loop_limit` (and the OpenAI-compatible adapter then asks for text only). A model that still calls tools fails the turn (`tool_loop`), recorded, never retried silently.
- **Page commands** are semantic (`show_products`, `highlight_products`, `show_product_preview`, `open_cart`, `show_cart_proposal`), never DOM operations. The widget maps them to the host page API ([HOST-CONTRACT.md](HOST-CONTRACT.md)) and reports `done`, `failed`, `rejected` or `stale` for each (`/api/v1/turns/{id}/ui-acks`).
- **Page context** comes from the widget only when the page changed: positions and product ids the visitor sees, filters, the product open, highlighted products and a short trail of recent actions. The server enriches visible ids with catalog facts (`lines_v1`) and treats everything from the browser as untrusted description.
- **Cart effects:** the model may only propose an exact line; the visitor's click, or their clear yes in the next turn, confirms it, revalidated and applied once (AUTHORITY.md).
- **Widget:** plain ES modules in a Shadow DOM, served by the service at `/widget/` (no build step); text is set as text, never as HTML.

## Retrieval (P4)
```text
search_products(query + filters) -> CatalogService: allowed ids (live data)
  -> Retriever (profile): query contract -> exact ids -> BM25 -> EmbeddingPort + exact cosine
     -> fusion -> abstain rules -> top k -> RetrievalResult {hits, trace}
  -> tool result: products with live price and stock (CatalogService), note on abstain
  -> ToolOutput.trace: EvidencePack + ladder trace -> turn record (schema 5), not the model
```
- `application/retrieval/`: `text` (normalization, identifiers), `documents` (retrieval units and versioned templates), `query` (query contract, rule filters for evaluation), `lexical` (BM25), `dense` (vector index and cache), `fusion` (RRF, DBSF), `profile` (the knobs), `service` (the ladder, EvidencePack). `domain/evidence.py` holds the provider-neutral EvidencePack; `adapters/outbound/embeddings.py` the embedding adapters.
- Retrievers are built once per site at startup (`bootstrap.build_retrieval`), from the profiles named in the settings; dense vectors load from the cache or are embedded then.
- Retrieval identifies units; it never supplies price or stock. Evidence enters the model's context only as tool results, which are data in the tool protocol; nothing is retrieved before the model asks. Details and evidence: [RETRIEVAL.md](RETRIEVAL.md).

## Context contract
A turn's context is a list of typed sections (D-024, [ADR 0003](adr/0003-context-and-sessions.md)):

| kind | trust | stability | placed in | budget behaviour |
|---|---|---|---|---|
| system_policy (core, overlay) | policy | static | system text | never dropped |
| site_profile | site_config | static | system text | must fit (configuration error otherwise) |
| session_summary | generated | per session | system text, fenced | whole or dropped |
| recent_turns | conversation | per turn | messages | oldest dropped first; starts with the visitor |
| page_context | untrusted | per turn | the user message, fenced as data | whole or dropped; older turns go first |
| user_input | conversation | per turn | last user message | never dropped |

- Stable content comes first (core policy, overlay, site profile), so a provider that caches a prompt prefix can reuse it; neither of our providers reported cached tokens on these prompts, so nothing depends on caching.
- Over the total budget (capped by the model window minus its output limit) the assembler drops older turns first; the page as it stands outlasts them (`ContextBudget` in `application/context.py` has the exact order). An overflow of policy and the current message is an error.
- The behaviour contract (`base_v2`) states the instruction hierarchy: application policy outranks everything; summary and page text are data; the model cannot authorise actions. This reduces, but does not remove, prompt-injection risk; authority for consequential actions stays deterministic and outside the model.

## Sessions
- **Application session** (ours): the canonical conversation for one visitor on one site, created by the server with a 128-bit random id. **Provider session** (e.g. a Live session and its resume token) and **transport connection** (HTTP request, later WebSocket/WebRTC) are separate and disposable: after a dropped connection, an expired provider session or a model switch, the next turn is rebuilt from the application session (its summary and recent messages).
- Storage (P6): PostgreSQL (`PostgresSessionStore`): the session row holds summary, page state, cart and offers; its messages are rows in order. Every store call carries a server-resolved scope (tenant, site, visitor) and every statement matches it, so a session of another scope is answered like a missing one. Each call is one short transaction; no model call runs inside one. One turn per session is a lease in the session row (claimed before the session is read, released at the end, lapsing after `lease_ttl_s` if a process dies). The in-memory store keeps the same contract for development and fast tests; deployments require a database.
- A session id is bound to its scope, including the visitor: another visitor holding the id, on the same site or another, gets 404 as for a missing session.
- History policy: recent messages verbatim; past a message count or token trigger, older messages are folded into a generated summary (D-031). The summary is conversation state with provenance, not a source of facts. The fold runs before the turn that triggers it, so that turn waits for it (0.3–0.7 s on text models).
- Session messages carry a channel (`text` now); voice transcripts (native or cascade) will become the same records. No audio, no permanent transcripts: sessions expire when idle and survive restarts until then.
- Later, proactive messages follow the same path: a browser or app event → a deterministic trigger and policy → context built from the session → the agent. The model never watches the site.

## Identity and tenant isolation (P6)
- Tenant → site → visitor. Tenants and sites come from the server's site registry (`sites.toml`, each site naming its tenant) and are written to the database at startup. A visitor is anonymous: a random id per browser and site, no account, no login (users are a later phase).
- `POST /api/v1/widget/bootstrap {site_id, token?}` (limited per client IP) returns a visitor token: the scope (tenant, site, visitor) and an expiry, signed by the server (HMAC-SHA256, `VAGENT_IDENTITY__TOKEN_SECRET`). A still valid token of the same site keeps its visitor; otherwise a new visitor is made. The widget keeps the token in the site's `localStorage` and sends it as `Authorization: Bearer` on every turn, ack and cart confirm; bodies name no site. An expired token or a deleted visitor answers 401 (a turn that still sends one of the deleted visitor's sessions gets 404 `unknown_session` first, since the sessions went with it), and the widget bootstraps again once.
- The token is a bearer credential for an anonymous visitor: it proves the server issued that scope, not who the person is. A site that lists `allowed_origins` (every commerce site must) is bootstrapped only from an exact matching `Origin` (403 `origin_not_allowed` otherwise); the CORS list is the configured origins plus every site's. Origins bind browsers only: a non-browser client can claim any Origin ([AUTHORITY.md](AUTHORITY.md)).
- Two layers keep tenants apart. Every store statement matches the scope (tenant, site, visitor). Under that, PostgreSQL row-level security on `visitors`, `sessions` and `messages`: each transaction declares its tenant and site (`set_config(..., true)`, gone at commit, so a pooled connection carries nothing over), and the service role sees and writes only rows of that scope; a statement without a declared scope sees nothing. `tenants` and `sites` are registry rows the service reads and registers at startup; they hold no visitor state and stay outside row-level security. The schema owner (migrations, maintenance) is not subject to the policies.

- Retention, deletion ("delete my data": `DELETE /api/v1/widget/visitor`), the daily prune and backups: [PRIVACY.md](PRIVACY.md).

## Visitor memory (P6)
- Remembered across conversations: a few preferences per visitor and site (`domain/memory.py`), one row per key from a fixed set (brand, avoid, budget, category, style, size, language), a value of at most 80 characters. Not a memory bucket, no transcripts, no vector recall; shop facts (prices, stock, orders) are always looked up live, never remembered.
- Written by the model through `remember_preference` / `forget_preference`, decided by code (`application/memory.py`). **Explicit**: the quote the model passes is found in the visitor's message this turn (case, spacing, Arabic diacritics and digit forms ignored) and the value is found in the quote (a budget by its numbers); kept for `memory.retention_days` (30) after it was last stated. **Inferred**: anything else; stored only with `memory.store_inferred` (off by default), with the model's confidence, for `memory.inferred_days` (7), and never over a valid explicit value. The quote itself is not stored: the row keeps key, value, kind, confidence, the session it came from and its expiry.
- Read on each turn with a visitor: explicit preferences, and inferred ones at or above `memory.min_confidence_to_use` (0.8), newest first, at most `memory.max_in_context` (8). They reach the model as a `visitor_preferences` section (trust `memory`), fenced and labelled as data that the current conversation overrides, after the site profile and before the summary; it has its own budget and is dropped after the summary when the total is short. The section and its tokens are in every turn record.
- Turns without a visitor (evaluations in process) neither read nor write memory, and the memory tools are not offered to them. `memory.enabled=false` turns it off for a deployment.

## Commerce sites (P7)
- A site with a `commerce` backend (WooCommerce) has no catalog fixture: its catalog is synchronized into PostgreSQL (migration 0004, row-level security like the P6 tables) by `vagent-catalog` (full, poll, hourly reconcile, webhook inbox), and the API swaps the site's `CatalogService` and index when the version moves ([ADR 0008](adr/0008-catalog-sync.md)). The tools use the same catalog service as on a fixture site.
- `CommercePort` (`application/ports.py`) is all the application knows of the shop: live offers, cart read and add, order proof; adapters `FixtureCommerce` and `WooCommerce` pass one contract ([ADR 0007](adr/0007-woocommerce.md)).
- Answers and actions use live terms (`application/live.py`): tool results re-priced from the shop, products it no longer sells dropped, hard constraints re-applied; `terms_verified=false` when the shop cannot be asked. The page context of a commerce site lists no prices.
- The cart is the shop's own ([ADR 0009](adr/0009-shop-cart.md)): the widget on the storefront reads the browser's Cart-Token and sends it with turns and confirms (never stored); a confirm is claimed, sent once and read back when unanswered. `lookup_order` reads an order with its guest proof only.

## Help sites (P7)
- A site with `docs = "/docs"` has help pages: they are read at startup from the pages the deployment serves (`http.docs_dir`, at `/docs/`), split by their own sections, and searched with the `docs-lexical` profile ([ADR 0010](adr/0010-docs-site.md)).
- Tools are offered by the data a site has (`ToolSpec.requires`): a help site gets `search_docs` and `show_docs_section`, a shop its catalog, cart and order tools; nothing branches on a kind of site. A site may name its own core prompt (`prompt = "docs_v1"`).
- `show_docs_section` emits `DocsSectionShown`; the InteractionDispatcher (which works without a catalog) sends `go_to_page` or `highlight_section`, and the widget moves after the reply and frames the section ([HOST-CONTRACT.md](HOST-CONTRACT.md)).

## Native voice (P8)
- Voice is a channel of the same agent ([ADR 0011](adr/0011-native-voice.md)). `RealtimeVoicePort` (`application/realtime.py`) is what the application needs from a speech-to-speech provider; `GeminiLiveVoice` (`adapters/outbound/voice`) speaks Gemini Live's WebSocket protocol, key in a header. `VoiceSession` (`application/voice.py`) runs one browser connection: context from `TurnService.voice_start` (the text context plus `voice_v1`), tools from `TurnService.voice_tools` (the same ToolRunner and InteractionDispatcher), final transcripts stored as `voice` messages of the same session.
- The provider session is a cache of the conversation, PostgreSQL the record: resume with the provider's handle, else rebuild from the stored turns. Leases are taken per stored turn, never for the connection; typed turns wait while voice is open ([ADR 0012](adr/0012-voice-sessions.md)).
- HTTP: `POST /api/v1/voice/tickets` (visitor token) then `WS /api/v1/voice/ws` (ticket in the first frame; binary PCM 16 kHz in, 24 kHz out; small JSON control and event messages; `adapters/inbound/http/voice.py`). Each site's model, voice, accent, style, cap and turn-detection settings are its `VoiceProfile`; the deployment turns voice on with `VAGENT_VOICE__*`.
- Records: `voice_turn` (latency to first audio, interruption, tool calls and the silence they caused, tokens by modality, list price), `voice_session` (end reason, reconnects, bytes, cost) and `voice_client` (what the browser measured: end of speech to first sound, interruption to silence).

## Cascade voice and app-owned barge-in (P9)
- Which lane where, and why public defaults to text: [ADR 0013](adr/0013-voice-lanes.md).
- Voice is an opt-in beta (D-089): offered only on the sites the deployment names in `VAGENT_VOICE__SITES`, with a "Beta" label on the microphone; the server refuses tickets elsewhere. Public defaults to text.
- A site's `VoiceProfile.lane` picks `native` or `cascade` and an optional `fallback_lane`; a connection starts on the first lane whose providers are configured. A fallback is a configuration switch, never a mid-call failover (D-084).
- Words typed while voice is on (`{"type": "text"}` on the voice socket, offered by `ready.typed`) are one more visitor turn in the same conversation, answered aloud: a reply being spoken is cut as speech over it would cut it, the words are stored as the visitor's message, and the cascade skips speech-to-text for them. At most 2000 characters and 10 a minute per connection.
- Within the native lane, `VoiceProfile.fallback` names another model and voice: after the primary fails to open twice in a row (unavailable, out of quota) or rejects the setup, the next connection opens on the fallback, rebuilt from the stored conversation, and the session stays on it. Never for a slow reply, a drop or a GoAway. `thinking = "none"` is for a model that takes no thinking setting.
- Cascade: `CascadeSession` (`application/cascade.py`) speaks the same browser protocol as `VoiceSession`. Browser audio goes to an `STTPort` stream; each finished utterance is a typed turn through `TurnService.handle(spoken_by=...)` (same context, tools, authority and storage, voice rules); the reply is spoken while it is written, first clause then sentence by sentence, never while a tool runs (`Sentences`, D-087); `TTSPort` turns each piece into audio. The user message is stored by the turn, the reply as far as it was heard.
- App-owned barge-in, both lanes (`application/interruption.py`): speech over the agent pauses it at once; length and level decide, or, with `barge_in_words`, the words of that speech do (one shared rule: a backchannel lets the agent go on, any other word takes over, an answer over the tail of a question is a turn; D-086, D-088). On the native lane held speech is sent to the provider only on a takeover, from its start; a side speech-to-text hears only that held speech. A takeover cancels a cascade turn still being written.
- WebRTC (D-090): `POST /api/v1/voice/livekit` admits the visitor as for a ticket, makes an opaque room on the deployment's LiveKit server, returns a token for that room only, and the API joins the room itself as the agent (`adapters/inbound/http/livekit.py`). The same session runs there through the `VoiceClient` seam: the microphone track in, the agent's track out, the socket's JSON messages on the room's data channel; playback (hold, cut) is the agent's.
- Speech adapters live in `adapters/outbound/speech`; the speech-to-text and text-to-speech providers are deployment settings (`VAGENT_SPEECH__*`: Deepgram streaming speech-to-text, Nova-3; Inworld streaming text-to-speech, TTS-2, PCM at 24 kHz, one streamed HTTP request per spoken piece; keys in a header). The cascade starts only with both; speech-to-text alone serves the native lane's word evidence. Records: `cascade_turn` (end of speech to transcript, first text, first chunk, whole reply and first audio; interruptions, backchannel pauses), and the voice session's backchannel and side-STT counts.

## Orchestration (P10)
- Routing and roles, and why return requests are PostgreSQL rows rather than a graph: [ADR 0014](adr/0014-orchestration.md).
- `Router` (`application/routing.py`) picks a `RoleProfile` (`domain/roles.py`) per text or cascade turn when `router.mode` is on: rules, then the previous role, then (mode `small_model`) one classification call, else `general`. The role chooses the core prompt and the tool subset; the session keeps the current role; each turn record carries role, route source and cue, routing time and model tier.
- `WorkflowPort` (`application/ports.py`): `start`, `resume` (a verified `UserEvent`, never model text), `get`, `recover`. Business steps are shared (`application/returns.py`); `PostgresReturnWorkflows` (`adapters/outbound/postgres/returns_workflow.py`, table `workflows`) is the engine. `run_recovery` finishes pending effects at startup and at every settle period.
- The LangGraph version of the same workflow is kept as an optional backend for more complex flows (`experiments/langgraph_returns`, dependency group `experiments`); the default runtime does not install it.
- `request_return` proposes (event `return_proposed`, command `show_return_proposal`); `POST /api/v1/returns/{id}` with the visitor token and an idempotency key is the only way to the effect.

## Voice execution (P11)
- Direct, hybrid and auto, the specialist and the stronger model: [ADR 0015](adr/0015-voice-execution.md).
- `ExecutionPolicy` (`application/execution.py`) decides twice: when a voice connection opens, which tools its model calls itself and which kinds of work it delegates (`Surface`); for each delegated task, a role, a specialist, or the specialist on the stronger model (`Decision`, with its reason).
- `Delegations` (`application/delegation.py`) coordinates one connection's delegated work: identity and generation, the deadline, one possible escalation, staleness, cancellation, and the record. `TurnService.delegated` runs the work; `VoiceSession` times the acknowledgement and gives the result back only while the visitor waits for it.
- Contracts: `domain/delegation.py` (`DelegationRequest`, `DelegatedResult`), `domain/specialists.py` (`SpecialistProfile`). A site lists its `specialists`; the deployment sets `VAGENT_EXECUTION__*` and, for escalation, `VAGENT_STRONG_MODEL__*`.
- Records: `delegation` (path, reason, role, specialist, tier, escalation, attempts with tokens and list price, why it was dropped, time to cancel), joined to its voice turn and backend turns by `delegation_id`. With `VAGENT_EXECUTION__DEMO` (refused in production) a connection may pick its mode and the widget shows the path.

## When something fails or is full (P12)
- **A model's provider fails:** `TurnService` may start the turn over once on the next approved model: the stronger falls back to the ordinary one, the ordinary one to `VAGENT_FALLBACK_MODEL__*`. Only while the visitor has seen nothing of the answer and no tool has written anything. The failed model rests for 30 s. Both attempts are records of the same turn (`fallback_from`).
- **The backend of hybrid voice is down:** with no fallback model, new connections open as direct, so the voice model does the work itself (`execution_reason: backend_model_down`).
- **A voice lane's provider fails:** the call ends with a message to type; for a minute new calls start on the site's `fallback_lane`. A lane never changes inside a call.
- **A turn lease that could not be released** (the database was busy) is released again in the background until it works or the lease has run out; shutdown waits at most 10 s for it.
- **Admission:** at most `VAGENT_LIMITS__MAX_CONCURRENT_TURNS` typed turns at once; the next is told `busy` (503, `Retry-After`) before it costs anything. Voice: two calls a process, one per client address, optionally fewer per site.
- `/health/ready` names these in `degraded` without turning unready.

## HTTP routing
- `router.py` only composes routers; each endpoint group has its own module (`health.py`, `turns.py`).
- Infrastructure endpoints are unversioned: `/health/live` (the process answers HTTP; no work) and `/health/ready` (every startup part loaded: database, model, sites, catalogs, retrieval index, turn service; until then 503 with the missing parts by name). With a database configured, each probe also runs one bounded query: an unreachable database, or a schema not at the version the release needs, answers 503 with `database` missing. Nothing else outside the process is probed.
- Product APIs live under `/api/v1/...`. Cross-origin browser calls are allowed only from the origins in `VAGENT_HTTP__CORS_ORIGINS`.
- Edge limits (P5) guard every turn before any model call: token buckets per client IP and per site, a daily cap on all turns (UTC day), and a request body limit; over a limit the answer is 429 with `Retry-After` (413 for a body). The client IP is the direct peer unless that peer is one of `VAGENT_HTTP__TRUSTED_PROXIES`; only then is the proxy's header believed. Limits live in process memory, like sessions.
- An optional static folder (`VAGENT_HTTP__SITE_DIR`, e.g. a demo store) is mounted at `/` after every route, so the host page, widget and API share one origin.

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
- P0 measures the runtime (startup, memory, CPU) into an append-only JSONL ledger. From P1 every turn appends a `TurnRecord` to the turn ledger. Schema 2 (P2): ids (turn, request, session, site), prompt version, prompt hash (core, site template, overlay), overlay version, context policy, model profile, each context section (source, trust, stability, offered and sent tokens, trimmed and why), estimated tokens by stability, the estimate method, stored and recent message counts, any summary attempt (folded messages, tokens before and after, usage, cost, time, error), reported tokens, cost at list price, time to first token, generation and total time, outcome and error kind. No message text.
- Turn logs carry `turn_id` and `session_id` through `structlog.contextvars`, next to the request id.
- From P5 each turn record can also go to a tracing backend as OpenTelemetry spans (turn, model, one per tool call; OpenInference kinds) over OTLP/HTTP protobuf: mapping in `observability/otel.py`, sending in `adapters/outbound/otlp.py` from a bounded queue that drops and counts instead of waiting. Off without `VAGENT_OBSERVABILITY__OTLP_ENDPOINT`; visitor content (message, reply, tool arguments) only with `TRACE_VISITOR_CONTENT`: the record carries the text in memory, never in its ledger line. The ledger stays the evaluation source.
- Retention: `vagent-prune` deletes turn records older than `RETENTION_DAYS` (default 30; a daily systemd timer on a server). While visitor text is kept, `GET /api/v1/widget/config` says for how long and the widget shows a one-line notice before the first message.

## Running on a server (P5)
One release is one commit, exported into its own folder and installed from `uv.lock` (`deploy/install.sh`: no dev tools, uv-managed Python, a plain non-editable install). A non-root, sandboxed systemd service runs it with one uvicorn worker (sessions, carts and limits are per process); it may write only to its state folder (ledgers, vector cache). Deploy = switch the `current` link and restart; roll back = point it back. TLS ends at the tunnel or proxy in front. The `Dockerfile` builds the same service for container hosts.
