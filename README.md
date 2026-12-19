<div align="center">

# Voice Agent V2

**A real-time website agent that talks with visitors in Arabic and English, by text or by voice, and acts on the page under rules the code enforces.**

Ask in Saudi Arabic or English, then search the shop, compare products, read policies, open pages and propose a cart add. A WooCommerce shop is the first site profile. The core is general.

<p>
  <img alt="Python: 3.14" src="https://img.shields.io/badge/Python-3.14-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="FastAPI: async API" src="https://img.shields.io/badge/FastAPI-async%20API-009688?style=flat-square&logo=fastapi&logoColor=white">
  <img alt="Pydantic: v2" src="https://img.shields.io/badge/Pydantic-v2-E92063?style=flat-square&logo=pydantic&logoColor=white">
  <img alt="Uvicorn: ASGI" src="https://img.shields.io/badge/Uvicorn-ASGI-499848?style=flat-square&logo=gunicorn&logoColor=white">
  <img alt="PostgreSQL: 18" src="https://img.shields.io/badge/PostgreSQL-18-4169E1?style=flat-square&logo=postgresql&logoColor=white">
  <img alt="SQLAlchemy: async" src="https://img.shields.io/badge/SQLAlchemy-async-D71F00?style=flat-square&logo=sqlalchemy&logoColor=white">
  <img alt="Alembic: migrations" src="https://img.shields.io/badge/Alembic-migrations-6BA81E?style=flat-square">
  <img alt="NumPy: vector search" src="https://img.shields.io/badge/NumPy-vector%20search-013243?style=flat-square&logo=numpy&logoColor=white">
</p>
<p>
  <img alt="Gemini Live: native voice" src="https://img.shields.io/badge/Gemini%20Live-native%20voice-4285F4?style=flat-square&logo=googlegemini&logoColor=white">
  <img alt="Gemini: embeddings" src="https://img.shields.io/badge/Gemini-embeddings-8E75B2?style=flat-square&logo=googlegemini&logoColor=white">
  <img alt="OpenRouter: model APIs" src="https://img.shields.io/badge/OpenRouter-model%20APIs-6566F1?style=flat-square&logo=openrouter&logoColor=white">
  <img alt="LangGraph: workflows" src="https://img.shields.io/badge/LangGraph-workflows-1C3C3C?style=flat-square&logo=langgraph&logoColor=white">
  <img alt="LiveKit: realtime media" src="https://img.shields.io/badge/LiveKit-realtime%20media-1F1F1F?style=flat-square&logo=livekit&logoColor=white">
  <img alt="WebRTC: audio" src="https://img.shields.io/badge/WebRTC-audio-333333?style=flat-square&logo=webrtc&logoColor=white">
  <img alt="WebSockets: realtime" src="https://img.shields.io/badge/WebSockets-realtime-0A66C2?style=flat-square">
  <img alt="SSE: streamed replies" src="https://img.shields.io/badge/SSE-streamed%20replies-0A66C2?style=flat-square">
</p>
<p>
  <img alt="WooCommerce: REST + webhooks" src="https://img.shields.io/badge/WooCommerce-REST%20%2B%20webhooks-96588A?style=flat-square&logo=woocommerce&logoColor=white">
  <img alt="JavaScript: embeddable widget" src="https://img.shields.io/badge/JavaScript-embeddable%20widget-F7DF1E?style=flat-square&logo=javascript&logoColor=black">
  <img alt="structlog: JSON logs" src="https://img.shields.io/badge/structlog-JSON%20logs-4B5563?style=flat-square">
  <img alt="OpenTelemetry: OTLP traces" src="https://img.shields.io/badge/OpenTelemetry-OTLP%20traces-425CC7?style=flat-square&logo=opentelemetry&logoColor=white">
  <img alt="Docker: image" src="https://img.shields.io/badge/Docker-image-2496ED?style=flat-square&logo=docker&logoColor=white">
  <img alt="systemd: services + timers" src="https://img.shields.io/badge/systemd-services%20%2B%20timers-30D475?style=flat-square">
  <a href="https://github.com/mahmoud-emad-dev/voice-agent-v2/actions/workflows/ci.yml"><img alt="GitHub Actions: CI" src="https://img.shields.io/badge/GitHub%20Actions-CI-2088FF?style=flat-square&logo=githubactions&logoColor=white"></a>
</p>
<p>
  <img alt="uv: locked" src="https://img.shields.io/badge/uv-locked-DE5FE9?style=flat-square&logo=uv&logoColor=white">
  <img alt="lint: Ruff" src="https://img.shields.io/badge/lint-Ruff-FCC21B?style=flat-square&logo=ruff&logoColor=black">
  <img alt="types: mypy strict" src="https://img.shields.io/badge/types-mypy%20strict-2A6DB2?style=flat-square">
  <img alt="tests: pytest" src="https://img.shields.io/badge/tests-pytest-0A9EDC?style=flat-square&logo=pytest&logoColor=white">
  <img alt="evals: Promptfoo" src="https://img.shields.io/badge/evals-Promptfoo-E0525B?style=flat-square">
  <a href="LICENSE"><img alt="license: MIT" src="https://img.shields.io/badge/license-MIT-green?style=flat-square"></a>
</p>

<p>
  <a href="#overview">Overview</a> ·
  <a href="#key-features">Features</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#measured-not-guessed">Measurements</a> ·
  <a href="#repository-structure">Structure</a> ·
  <a href="#quality">Quality</a> ·
  <a href="#running-locally">Run locally</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#deployment">Deployment</a> ·
  <a href="#documentation">Docs</a> ·
  <a href="#roadmap">Roadmap</a>
</p>

</div>

---

## Overview

Voice Agent V2 is one FastAPI service plus an embeddable widget. A site loads the widget with a single module script. Visitors type or speak in Arabic (Saudi by default) or English, and the agent answers from the site's own data: its product catalog, its policy and help pages, and the visitor's cart.

It is not a chatbot wrapper. The model calls typed tools; deterministic services run them and check what they may do. A dispatcher turns verified results into allow-listed page commands: product cards, highlights, opening a page, a cart proposal. Nothing that changes a shop happens on model text alone. A cart add needs the visitor's own confirm, and the service checks it again before acting.

Text and voice are two ways into the same agent. They share the tools, authority rules, retrieval, memory and storage, so a rule or a fix written once holds in both.

### At a glance

| Area | What is implemented |
| --- | --- |
| Channels | Streamed text turns, and realtime voice (beta) with live captions and interruption |
| Languages | Arabic (Saudi dialect by default) and English, with a two-way switch in the widget |
| Shop | WooCommerce catalog sync, signed webhooks, periodic reconcile, cart proposals confirmed by the visitor, order lookup |
| Help sites | A second site profile answers from an Arabic/English help website and opens the right section |
| Retrieval | Lexical and dense legs joined by weighted rank fusion; profiles chosen per site; evaluated on frozen sets |
| Orchestration | Role routing, specialists, one step up to a stronger model, durable workflows for returns |
| State | PostgreSQL 18 with row-level security per site; sessions, visitor identity, opt-in memory, retention and deletion |
| Widget | Plain JavaScript modules, no framework or build step: a bottom sheet on phones, a movable panel on desktop |
| Safety | Authority matrix; per-IP, per-site and daily limits; bounded voice capacity; secrets never logged |
| Observability | JSON logs, turn and cost ledgers, OTLP traces, readiness that names what is missing or degraded |
| Delivery | One-commit releases with automatic rollback, systemd units, nightly backups and pruning, a container image |

## Key features

### Conversation
- **One core, several channels.** Each channel keeps the session lifecycle its protocol needs; business logic is never duplicated between them.
- **Arabic first.** Arabic-aware normalisation in search, mixed Arabic/English product names, key terms taken from the catalog, and spoken rules for prices, units and model numbers.
- **Voice built for real use.** Live captions, speaking over the agent, reconnects that resume the conversation, and minimising the widget without ending the call.
- **Sessions that last.** A conversation survives a restart or a dropped connection, and long ones are summarised within a token budget.

### Acting on the site
- **Typed tools with authority.** Every call is validated, scoped to the site, bounded in time and rounds, and recorded. See [Authority](docs/AUTHORITY.md).

| Kind | Tools | Who makes it happen |
| --- | --- | --- |
| Read | `search_products` `get_product` `get_policy` `get_cart` `lookup_order` `check_return` `search_docs` | The model asks, the service checks |
| Page | `open_page` `show_docs_section` | Allow-listed commands from verified results |
| Proposal | `propose_add_to_cart` `request_return` | Shows a card; only the visitor's click acts |
| Memory | `remember_preference` `forget_preference` | Opt-in, scoped to the visitor |

- **Effects that happen once.** A confirm checks price and stock again and acts at most once, whatever the clicks, retries or lost answers. Payment stays in the shop's own checkout.
- **Durable workflows.** A return request waits for the visitor, survives a crash and resumes. The flow was built on PostgreSQL, which the service runs, and on LangGraph behind the same port for flows that grow more complex ([ADR 0014](docs/adr/0014-orchestration.md)).

### Knowledge and data
- **Real shop data.** Catalog sync, HMAC-signed webhooks, a periodic reconcile, live price and stock checks, and a small [companion plugin](clients/woocommerce/) for the page API.
- **Retrieval you can measure.** Lexical and embedding search joined by weighted fusion, tuned on a development set and confirmed once on a held-out one. See [Retrieval](docs/RETRIEVAL.md).
- **Privacy by default.** Opt-in memory with a confidence threshold, daily retention, and a delete button in the widget. See [Privacy](docs/PRIVACY.md).

### Running it
- **Cost and latency are recorded.** Every turn keeps its model, latency stages, tokens and list price; `vagent-usage` reports them by site. See [Cost](docs/TCO.md).
- **It degrades on purpose.** A configurable fallback model, honest "busy" answers before work is accepted, and search that still works when the embedding provider is down.

## Architecture

The service is a modular monolith with hexagonal-lite boundaries. Domain and application code own the contracts. Providers, frameworks and databases sit in adapters, and only the composition root picks the concrete ones. A test checks this direction.

```mermaid
flowchart TB
    W["Widget on the site"] <-->|"text: HTTP + SSE"| API["FastAPI service"]
    W <-->|"voice: WebRTC or WebSocket"| API
    API --> T["Text turns<br/>and cascade voice"]
    API --> V["Native voice<br/>Gemini Live"]
    T <--> M["Text model<br/>OpenAI-compatible API"]
    T --> C["Shared core<br/>typed tools, authority,<br/>retrieval, memory"]
    V --> C
    C --> PG[("PostgreSQL 18")]
    C <--> WOO["WooCommerce"]
    C -->|"verified UI commands"| W
```

| Layer | Owns | Must not |
| --- | --- | --- |
| `domain` | Sites, sessions, carts, roles: plain typed objects | Do any I/O |
| `application` | Turns, voice sessions, tools, retrieval, workflows, and the ports they need | Import adapters, settings or HTTP libraries |
| `adapters/inbound` | HTTP, streaming, WebSocket, WebRTC, webhooks | Hold business rules |
| `adapters/outbound` | Models, speech, shop, PostgreSQL, embeddings, traces | Decide what the agent may do |
| `main` and `bootstrap` | Choosing the real adapters from typed settings | Be imported by the layers above |

### A text turn

```mermaid
sequenceDiagram
    autonumber
    participant V as Visitor
    participant W as Widget
    participant A as API (/api/v1)
    participant T as TurnService
    participant M as Text model
    participant R as ToolRunner
    participant S as Shop + retrieval

    W->>A: POST /widget/bootstrap (site)
    A-->>W: visitor token
    V->>W: "عندكم سماعات بأقل من 200 ريال؟"
    W->>A: POST /turns/stream (token, session, message, page context)
    A->>T: handle turn (site scope, limits checked)
    T->>M: prompt + history + tool specs
    M-->>T: tool call search_products(...)
    T->>R: validate + authorize
    R->>S: search catalog
    S-->>R: verified products
    R-->>T: tool result + UI commands
    T->>M: tool result
    M-->>T: streamed reply text
    T-->>A: deltas, product cards, highlights
    A-->>W: SSE events
    W-->>V: reply, cards, page highlight
    W->>A: POST /turns/{id}/ui-acks (what the page did)
```

A cart add goes one step further. The model may only *propose* it: the widget shows the exact terms, the visitor confirms, and the service checks price and stock again before it adds the item.

### A voice turn, in outline

```mermaid
sequenceDiagram
    participant V as Visitor
    participant W as Widget
    participant A as Voice session
    participant C as Shared core

    V->>W: speaks, in Arabic or English
    W->>A: live audio
    A->>C: asks for a tool (search, policy, cart offer)
    C-->>A: checked result
    A-->>W: spoken answer, live captions, product cards
    V-->>W: speaks over the agent
    W-->>A: the agent stops and listens
```

The voice model gets no extra powers: it asks for the same tools, under the same rules, as a typed turn. If the visitor interrupts, the conversation keeps only what they actually heard.

### Design choices

| Choice | Why |
| --- | --- |
| The model proposes, code decides | Model text can be wrong or manipulated; authority has to be checkable |
| One modular monolith | One deploy, one transaction, and boundaries kept by tests instead of a network |
| Vector search in the process | Exact and fast at this catalog size, with no extra service to run |
| PostgreSQL row-level security | Sites stay apart in the database, not only in the code |
| A fallback only before anything is shown or written | Starting over later could contradict the answer or repeat an effect |

More in [Architecture](docs/ARCHITECTURE.md), the [decision log](docs/DECISIONS.md) and the [ADRs](docs/adr/).

## Measured, not guessed

Every phase fixes its targets and evaluation set before the code, and ends at a numeric gate. Some results:

| What | Result | Source |
| --- | --- | --- |
| Hybrid search (v1) on the held-out set, run once | hit@5 0.963, MRR 0.914 | [Retrieval](docs/RETRIEVAL.md) |
| Native voice: end of speech to first sound | 1.0 s median, 1.6 s p95 | [P12](docs/phases/P12.md) |
| Typed chat on one process | 50 active visitors, p95 3.3 s (simulated model taking 1 s) | [P12](docs/phases/P12.md) |
| Database restored from a dump (200,000 messages) | 8.7 s from total loss to ready | [P12](docs/phases/P12.md) |
| Failure drills | One effect, never two, in every drill | [P12](docs/phases/P12.md) |

The limits are written down too, in the same reports and in the [backlog](docs/BACKLOG.md).

## Repository structure

```text
voice-agent-v2/
├── src/vagent/
│   ├── domain/          # sites, sessions, carts, roles (no I/O)
│   ├── application/     # turns, voice sessions, tools, retrieval, cart, memory, workflows
│   ├── adapters/        # inbound: HTTP, voice, webhooks; outbound: models, speech, shop, database, traces
│   ├── config/          # typed settings
│   ├── observability/   # logging, turn ledger, tracing
│   ├── prompts/         # versioned system prompts
│   └── main.py          # app factory and lifespan; bootstrap.py picks the adapters
├── web/                 # the widget, a test shop page, an Arabic/English help website
├── clients/             # WooCommerce companion plugin; minimal chat page
├── migrations/          # Alembic migrations
├── deploy/              # systemd units, install and release scripts, settings template
├── evals/               # text, tools, routing, retrieval, voice and end-to-end evaluation
├── experiments/         # the return workflow on LangGraph
├── scripts/             # fixture builder, load smoke, resource snapshot
├── tests/               # unit, contract, PostgreSQL and browser tests
└── docs/                # design, decisions, operations, phase reports
```

## Quality

Every commit has to pass the same gate, locally and in CI:

| Check | Command |
| --- | --- |
| Lint and format | `uv run ruff check .` and `uv run ruff format --check .` |
| Types | `uv run mypy` (strict, over `src`, `tests`, `scripts`, `evals`, `migrations`) |
| Tests | `uv run pytest -q`: more than 900 tests |
| Lockfile | `uv lock --check` |
| Image | CI builds the container image, starts it and waits for `/health/ready` |

- **PostgreSQL tests** run on PostgreSQL 18, with the same roles and row-level security as a server.
- **Browser tests** drive the real widget in headless Chrome: turns, cards, page actions, cart confirm, phone and desktop layouts.
- **Architecture and contract tests** check the import direction, and the same promises over every model adapter.
- **Evaluations** live outside the unit tests: golden conversations, tool use, routing, retrieval, voice clips, and a frozen 30-task suite on a real shop. See [Evaluation](docs/EVALUATION.md).

## Running locally

You need [uv](https://docs.astral.sh/uv/). It installs the pinned Python (3.14). Without a database the service keeps state in memory, and without a model key it uses a fake model that echoes the message.

```bash
git clone https://github.com/mahmoud-emad-dev/voice-agent-v2.git && cd voice-agent-v2
uv sync --locked
uv run uvicorn vagent.main:create_app --factory --port 8000
```

Talk to it from another terminal, the way the widget does:

```bash
curl localhost:8000/health/ready
TOKEN=$(curl -s localhost:8000/api/v1/widget/bootstrap -H 'Content-Type: application/json' \
  -d '{"site_id": "demo-perfume"}' | jq -r .token)
curl -s localhost:8000/api/v1/turns -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" -d '{"message": "عندكم عود؟"}' | jq .
```

[Development](docs/DEVELOPMENT.md) covers the widget on a test shop, PostgreSQL and the evaluations. To embed the widget on a site:

```html
<script type="module" src="https://AGENT/widget/widget.js"
        data-api="https://AGENT" data-site="SITE_ID"></script>
```

The page API a site implements is in the [host contract](docs/HOST-CONTRACT.md).

## Configuration

Settings are typed and come from `VAGENT_*` environment variables or a `.env` file; a double underscore separates group and name. The main groups:

| Group | Controls | For example |
| --- | --- | --- |
| `HTTP` | Allowed origins, trusted proxies, served folders | `VAGENT_HTTP__CORS_ORIGINS` |
| `MODEL`, `FALLBACK_MODEL`, `STRONG_MODEL`, `SUMMARY_MODEL` | Which model does which work, with its price | `VAGENT_MODEL__MODEL_ID` |
| `DATABASE`, `SESSIONS` | Connection, pool, leases | `VAGENT_DATABASE__URL` |
| `IDENTITY`, `MEMORY` | Visitor tokens, opt-in memory, retention | `VAGENT_MEMORY__ENABLED` |
| `RETRIEVAL` | Search profile per kind of content, embeddings | `VAGENT_RETRIEVAL__PRODUCTS_PROFILE` |
| `SITES`, `COMMERCE` | Which sites are served, shop sync and timeouts | `VAGENT_SITES__EXTRA_FILE` |
| `ROUTER`, `EXECUTION` | Role routing and how voice work is carried out | `VAGENT_ROUTER__MODE` |
| `VOICE`, `SPEECH`, `LIVEKIT` | Voice sites, capacity, media server | `VAGENT_VOICE__ENABLED` |
| `LIMITS` | Per-IP, per-site, daily and concurrent caps | `VAGENT_LIMITS__DAILY_TURN_CAP` |
| `OBSERVABILITY` | Logs, ledgers, traces, retention | `VAGENT_OBSERVABILITY__OTLP_ENDPOINT` |

The variables are listed in [Configuration](docs/CONFIGURATION.md), with comments and defaults in [`.env.example`](.env.example) and [`deploy/vagent.env.example`](deploy/vagent.env.example). Keys go in the environment or a secrets folder, never in the repository.

## Deployment

The lifecycle is **development → staging → production**. A release is a single commit, exported into its own folder and switched in as one unit:

```bash
git archive <commit> | tar -x -C /opt/vagent/releases/<commit>
deploy/release.sh /opt/vagent/releases/<commit>   # install, check, switch, wait for ready; else roll back
```

- **Checked before the switch:** the new release proves its settings and database schema while the old one still serves.
- **Rolled back by itself:** if `/health/ready` does not turn green, the previous release comes back.
- **Least privilege:** a sandboxed, non-root systemd unit, and separate database roles for migrations and for the service.
- **Looked after:** timers refresh the catalog, prune old records and back up the database; [runbooks](docs/deployment/RUNBOOKS.md) cover outages, restores and key rotation.
- **Shared or dedicated:** the same release serves several clients or one client alone, by settings. See [Environments](docs/ENVIRONMENTS.md).
- **Or a container:** the `Dockerfile` builds the same service. It starts with no site until one is configured.

Details are in [Releases](docs/deployment/RELEASES.md) and [Portability](docs/deployment/PORTABILITY.md).

## Documentation

| Topic | Documents |
| --- | --- |
| Design | [Brief](docs/00_BRIEF.md) · [Architecture](docs/ARCHITECTURE.md) · [Turn flows](docs/FLOWS.md) · [Authority](docs/AUTHORITY.md) · [Privacy](docs/PRIVACY.md) |
| Build and run | [Development](docs/DEVELOPMENT.md) · [Configuration](docs/CONFIGURATION.md) · [Host contract](docs/HOST-CONTRACT.md) |
| Operate | [Environments](docs/ENVIRONMENTS.md) · [Releases](docs/deployment/RELEASES.md) · [Runbooks](docs/deployment/RUNBOOKS.md) · [Portability](docs/deployment/PORTABILITY.md) |
| Evidence | [Evaluation](docs/EVALUATION.md) · [Retrieval](docs/RETRIEVAL.md) · [Data card](docs/DATA-CARD.md) · [Cost](docs/TCO.md) · [Phase reports](docs/phases/) |
| History | [Decisions](docs/DECISIONS.md) · [ADRs](docs/adr/) · [Lessons](docs/LESSONS.md) · [Backlog](docs/BACKLOG.md) |

## Roadmap

| Release | What it brought | Status |
| --- | --- | --- |
| **R1** | Text agent, tools, retrieval, durable state, deployment | Done |
| **R2** | A real WooCommerce shop, a help site, realtime voice, the voice widget | Done |
| **R3** | Orchestration, voice execution modes, production hardening | Done |
| **Planned** | AWS deployment: the service and its database on AWS | Next |
| **Planned** | OpenAI models, directly from OpenAI, next to Gemini | Next |

The [phase reports](docs/phases/) hold the targets and results of each step.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © 2026 Mahmoud Emad
