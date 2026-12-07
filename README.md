<div align="center">

# Voice Agent V2

**A real-time website agent that talks with visitors in Arabic and English, by text or by voice, and acts on the page under rules the code enforces.**

Ask in Saudi Arabic or English, then search the shop, compare products, read policies, open pages and propose a cart add. A WooCommerce shop is the first site profile. The core is general.

<p>
  <img alt="Python 3.14" src="https://img.shields.io/badge/Python-3.14-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-async%20API-009688?style=flat-square&logo=fastapi&logoColor=white">
  <img alt="Pydantic v2" src="https://img.shields.io/badge/Pydantic-v2-E92063?style=flat-square&logo=pydantic&logoColor=white">
  <img alt="PostgreSQL 18" src="https://img.shields.io/badge/PostgreSQL-18-4169E1?style=flat-square&logo=postgresql&logoColor=white">
  <img alt="SQLAlchemy and Alembic" src="https://img.shields.io/badge/SQLAlchemy%20%2B%20Alembic-2.1-D71F00?style=flat-square&logo=sqlalchemy&logoColor=white">
</p>
<p>
  <img alt="Gemini Live" src="https://img.shields.io/badge/Gemini%20Live-native%20voice-4285F4?style=flat-square&logo=googlegemini&logoColor=white">
  <img alt="LiveKit WebRTC" src="https://img.shields.io/badge/LiveKit-WebRTC-1F1F1F?style=flat-square&logo=webrtc&logoColor=white">
  <img alt="WebSockets" src="https://img.shields.io/badge/WebSockets-realtime-0A66C2?style=flat-square">
  <img alt="WooCommerce" src="https://img.shields.io/badge/WooCommerce-REST%20%2B%20webhooks-96588A?style=flat-square&logo=woocommerce&logoColor=white">
  <img alt="OpenTelemetry" src="https://img.shields.io/badge/OpenTelemetry-OTLP%20traces-425CC7?style=flat-square&logo=opentelemetry&logoColor=white">
</p>
<p>
  <img alt="uv" src="https://img.shields.io/badge/uv-locked-DE5FE9?style=flat-square&logo=uv&logoColor=white">
  <img alt="Ruff" src="https://img.shields.io/badge/lint-Ruff-FCC21B?style=flat-square&logo=ruff&logoColor=black">
  <img alt="mypy strict" src="https://img.shields.io/badge/types-mypy%20strict-2A6DB2?style=flat-square">
  <img alt="pytest" src="https://img.shields.io/badge/tests-pytest-0A9EDC?style=flat-square&logo=pytest&logoColor=white">
  <img alt="Docker" src="https://img.shields.io/badge/Docker-image-2496ED?style=flat-square&logo=docker&logoColor=white">
</p>

<p>
  <a href="#overview">Overview</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#key-features">Features</a> ·
  <a href="#repository-structure">Structure</a> ·
  <a href="#quality">Quality</a> ·
  <a href="#running-locally">Run locally</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#deployment">Deployment</a> ·
  <a href="#roadmap">Roadmap</a>
</p>

</div>

---

## Overview

Voice Agent V2 is one FastAPI service plus an embeddable widget. A site loads the widget with a single module script. Visitors type or speak in Arabic (Saudi by default) or English. The agent answers from the site's own data: its product catalog, its policy and help pages, and the visitor's cart.

It is not a chatbot wrapper. The model calls typed tools; deterministic services run them and check what they may do. A small dispatcher turns verified results into allow-listed UI commands: product cards, highlights, opening a page, a cart proposal. Nothing that changes a shop happens on model text alone. A cart add needs the visitor's own confirm, and the service checks it again before acting.

There are two ways to talk:

- **Text** (the default): streamed replies over HTTP, with product cards and page actions.
- **Voice (beta)**: a native realtime lane on Gemini Live, carried over WebRTC (LiveKit) or a WebSocket, with live captions, interruption (barge-in) and an animated orb. A cascade lane (streaming speech-to-text → the same text turn → streaming text-to-speech) is also built in and is measured against the native lane.

Every lane uses the same core: the same tools, authority rules, retrieval, memory and storage.

### At a glance

| Area | What is implemented |
| --- | --- |
| Channels | Streamed text turns (SSE); native voice on Gemini Live over WebRTC or WebSocket; a cascade voice lane (Deepgram Nova-3 speech-to-text, Inworld text-to-speech) |
| Languages | Arabic (Saudi dialect by default) and English, with a two-way language switch in the widget |
| Shop | WooCommerce catalog sync, signed webhooks, periodic reconcile, cart proposals confirmed by the visitor, order lookup |
| Help sites | A second site profile answers from an Arabic/English help website |
| Retrieval | Lexical and dense legs joined by weighted rank fusion; profiles chosen per site; evaluated on frozen sets |
| State | PostgreSQL 18 with row-level security per site; sessions, visitor identity, opt-in memory, retention and deletion |
| Widget | Plain JavaScript modules, no framework or build step: a bottom sheet on phones, a movable panel on desktop, product cards, live captions |
| Safety | Authority matrix, per-IP, per-site and daily limits, bounded voice capacity, secrets only in headers, never logged |
| Observability | JSON logs, turn and cost ledgers, OTLP traces, readiness that names what is still loading |
| Delivery | One-commit releases with automatic rollback, systemd units, nightly backups and pruning, a container image |

---

## Screenshots

<table>
  <tr>
    <td width="68%">
      <img src="docs/screenshots/store-desktop.png" alt="The agent on a WooCommerce shop on desktop, with product cards in the widget and the matching product highlighted on the page" width="100%" />
      <p><strong>Desktop:</strong> a question finds products. The widget shows cards and the page highlights the match.</p>
    </td>
    <td width="32%">
      <img src="docs/screenshots/store-phone.png" alt="The agent as a bottom sheet on a phone, answering in Arabic with a product card" width="100%" />
      <p><strong>Phone:</strong> the bottom sheet, in Arabic.</p>
    </td>
  </tr>
</table>

More screenshots will be added to `docs/screenshots/`:

| File | Shows |
| --- | --- |
| `voice-orb.png` | A voice conversation: the orb, live captions and interruption |
| `cart-proposal.png` | A cart proposal and the visitor's confirm |
| `help-site.png` | The same agent answering on the help website |
| `language-switch.png` | The Arabic/English switch on one conversation |

---

## Architecture

The service is a modular monolith with hexagonal-lite boundaries. Domain and application code own the contracts. Providers, frameworks and databases sit in adapters, and only the composition root picks the concrete ones. A test checks this direction.

### System

```mermaid
flowchart LR
    V((Visitor)) --> W["Widget<br/>web/widget (JS module)"]
    H["Host page<br/>shop or help site"] -. page API .- W

    W -->|"HTTPS: bootstrap, turns (SSE), confirms"| API["FastAPI service<br/>/api/v1"]
    W <-->|"WebRTC (LiveKit) or WebSocket<br/>audio + captions + UI commands"| VOICE["Voice session<br/>/api/v1/voice"]

    subgraph Core["Shared application core"]
        TS["TurnService<br/>context, prompts, memory"]
        TR["ToolRunner<br/>typed tools + authority"]
        RET["Retrieval<br/>lexical + dense, rank fusion"]
        DISP["Interaction dispatcher<br/>verified results to UI commands"]
    end

    API --> TS
    VOICE -->|"native lane"| GL["Gemini Live<br/>realtime audio"]
    VOICE -->|"cascade lane"| STT["Streaming STT"] --> TS
    TS --> TTS["Streaming TTS"] --> VOICE
    GL -->|tool calls| TR
    TS --> LLM["Text model<br/>OpenAI-compatible chat"]
    TS --> TR
    TR --> RET
    TR --> DISP
    DISP --> W

    RET --> PG[("PostgreSQL 18<br/>sessions, visitors, catalog, usage<br/>row-level security")]
    TS --> PG
    TR -->|"products, cart, orders"| WOO["WooCommerce<br/>REST API"]
    WOO -->|"signed webhooks"| API
    API --> OBS["Logs, ledgers,<br/>OTLP traces"]
```

```text
TEXT            -> text turn orchestration -------------┐
CASCADE: STT    -> text turn orchestration -> TTS ------|-> shared application/domain core
NATIVE REALTIME -> realtime session / coordinator ------|   tools, state, retrieval, authority, events
```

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

A cart add goes one step further. The model may only *propose* it. The widget shows the exact terms, and the visitor's confirm goes to `POST /cart/proposals/{id}/confirm`, where the service checks price and stock again before it adds the item. Each confirm acts at most once.

### A voice turn (native lane)

```mermaid
sequenceDiagram
    autonumber
    participant V as Visitor
    participant W as Widget
    participant A as API
    participant L as LiveKit room
    participant G as Gemini Live
    participant R as ToolRunner

    W->>A: POST /voice/livekit (visitor token)
    A->>A: admit (capacity, per-IP and per-site limits)
    A->>L: create an opaque room, join as the agent
    A-->>W: token for that room only
    W->>L: microphone track
    L->>A: audio
    A->>G: realtime audio stream
    G-->>A: audio + transcripts
    G->>R: tool call (same tools and rules as text)
    R-->>G: verified result
    A-->>L: agent audio + captions + UI commands (data channel)
    L-->>W: plays, shows captions and cards
    V-->>W: speaks over the agent (barge-in)
    W-->>A: interruption: playback is cut and the turn is stored as heard
```

Where a design choice was made, the reasons are recorded in `docs/DECISIONS.md` and `docs/adr/`.

---

## Key features

- **One core, several channels.** Text, native voice and cascade voice share the same tools, authority, retrieval, memory, events and storage. Each channel keeps the session lifecycle its protocol needs.
- **Typed tools with authority.** `search_products`, `get_product`, `get_policy`, `get_cart`, `propose_add_to_cart`, `open_page` and `lookup_order` are validated, scoped to the site and run by deterministic services. See [`docs/AUTHORITY.md`](docs/AUTHORITY.md).
- **Safe effects.** UI commands come from an allow-list. Cart adds are proposals; only the visitor's confirm makes one happen, and the service checks it again first. Payment stays in the shop's own checkout.
- **Arabic first.** Saudi Arabic is the default dialect, English is fully supported, and mixed Arabic/English product names work. Keyterms come from the catalog. Spoken replies follow voice rules for prices, units and model numbers.
- **Real shop data.** WooCommerce catalog sync, HMAC-signed webhooks, a periodic reconcile, and a small companion plugin (`clients/woocommerce/`) for the page API.
- **Retrieval you can measure.** Lexical (Arabic-aware normalisation) and dense legs, joined by weighted rank fusion. Profiles are set per site. Frozen dev and held-out sets come with a scorer. See [`docs/RETRIEVAL.md`](docs/RETRIEVAL.md).
- **Durable state and privacy.** Sessions survive restarts and a dropped connection. Memory is opt-in and has a confidence threshold. Visitors can delete their data from the widget. Retention runs every day. See [`docs/PRIVACY.md`](docs/PRIVACY.md).
- **Voice built for real use.** WebRTC through LiveKit, a WebSocket fallback, bounded capacity per deployment and per IP, reconnects with resume, live captions from the server, barge-in, and minimising the widget without ending the call.
- **Costs and latency are recorded.** Every turn is recorded with its lane, model, latency stages, tokens and list price. Voice usage is metered per session. See [`docs/TCO.md`](docs/TCO.md).

---

## Repository structure

```text
voice-agent-v2/
├── src/vagent/
│   ├── domain/                 # sites, profiles, value objects (no I/O)
│   ├── application/            # use cases: turns, voice and cascade sessions, cart, memory
│   │   ├── tools/              # tool specs, ToolRunner, shop/docs/memory tools
│   │   ├── retrieval/          # lexical, dense, fusion, profiles
│   │   └── services/           # catalog and docs services
│   ├── adapters/
│   │   ├── inbound/http/       # FastAPI routes: widget, turns, voice, LiveKit, webhooks, health
│   │   └── outbound/           # llm, voice (Gemini Live), speech (STT/TTS), commerce, postgres, docs, embeddings, OTLP
│   ├── config/                 # typed settings (VAGENT_*)
│   ├── observability/          # logging, turn ledger, tracing
│   ├── prompts/                # versioned system prompts: text, voice, help site, summaries
│   ├── fixtures/               # demo shops used by tests and evals
│   └── main.py                 # composition root: picks the adapters
├── web/
│   ├── widget/                 # the embeddable widget (JS module, CSS, voice worklet)
│   ├── test-host/              # a small shop page for local testing
│   └── docs-site/              # an Arabic/English help website (second site profile)
├── clients/                    # minimal chat page; WooCommerce companion plugin
├── migrations/                 # Alembic migrations (PostgreSQL)
├── deploy/                     # systemd units, install and release scripts, settings template
├── evals/                      # text, tools, retrieval, voice and end-to-end evaluation
├── benchmarks/                 # resource and turn ledgers
├── scripts/                    # fixture builder, load smoke, resource snapshot
├── tests/                      # unit, contract, PostgreSQL and browser tests
├── docs/                       # brief, architecture, authority, privacy, decisions, phases
└── Dockerfile
```

---

## Quality

Every commit has to pass the same gate, locally and in CI:

| Check | Command |
| --- | --- |
| Lint | `uv run ruff check .` |
| Format | `uv run ruff format --check .` |
| Types | `uv run mypy` (strict, over `src`, `tests`, `scripts`, `evals`, `migrations`) |
| Tests | `uv run pytest -q`: **755 passed**, 7 skipped without optional services |
| Lockfile | `uv lock --check` |

- **PostgreSQL tests** run against PostgreSQL 18 when `VAGENT_TEST_DATABASE_URL` is set. Each run creates its own database with the same roles as a server.
- **Browser end-to-end tests** (`tests/test_browser_e2e.py`) drive the real widget on the test host in headless Google Chrome: text turns, cards, page actions, cart confirm, phone and desktop layouts.
- **Architecture tests** check that domain and application never import adapters, settings or HTTP libraries.
- **Model contract tests** run the same promises over every model adapter.
- **Evaluations** live outside the unit tests:
  - golden text and tool cases (Promptfoo);
  - retrieval sets with a scorer;
  - voice clips measured for word error, entity and number accuracy, and latency per stage;
  - a frozen 30-task suite on a real shop.

  The rubric and the rules are in [`docs/EVALUATION.md`](docs/EVALUATION.md).

---

## Running locally

You need [uv](https://docs.astral.sh/uv/). It installs the Python version pinned in `.python-version` (3.14).

```bash
uv sync --locked              # create .venv from uv.lock
uv run pytest -q              # run the tests
```

Start the service. Without a database it keeps state in memory, and without a model key it uses a fake model that echoes the message:

```bash
uv run uvicorn vagent.main:create_app --factory --port 8000 2>&1 | jq .   # JSON logs on stderr
curl localhost:8000/health/ready
```

Talk to it the way the widget does:

```bash
TOKEN=$(curl -s localhost:8000/api/v1/widget/bootstrap -H 'Content-Type: application/json' \
  -d '{"site_id": "demo-perfume"}' | jq -r .token)
curl -s localhost:8000/api/v1/turns -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" -d '{"message": "عندكم عود؟"}' | jq .
# continue the same conversation with the session_id from the reply:
curl -s localhost:8000/api/v1/turns -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" -d '{"session_id": "<session_id>", "message": "والمسك؟"}' | jq .
```

To see the widget on a small shop, turn on a model with tools (`VAGENT_MODEL__TOOLS=true`):

```bash
VAGENT_HTTP__CORS_ORIGINS='["http://localhost:8080"]' uv run uvicorn vagent.main:create_app --factory --port 8000
python -m http.server 8080   # then open http://localhost:8080/web/test-host/?api=http://localhost:8000
```

`clients/chat/` holds a minimal chat page for manual testing (`python -m http.server 8080 -d clients/chat`).

**With PostgreSQL**, set `VAGENT_DATABASE__URL`. Migrate as the owner role first, then start the service as `vagent`. The setup and roles are in `deploy/postgres-setup.sql`.

```bash
VAGENT_DATABASE__URL='postgresql+psycopg://vagent_migrate@/vagent?host=/run/postgresql' uv run alembic upgrade head
```

**Embedding the widget on a site** takes one module script and a small page API that the host implements. See [`docs/HOST-CONTRACT.md`](docs/HOST-CONTRACT.md).

**Evaluations:**

```bash
PROMPTFOO_PYTHON=.venv/bin/python npx promptfoo@0.123.1 eval -c evals/promptfooconfig.yaml   # golden text cases (Node 22+)
uv run python evals/retrieval/run.py --set evals/retrieval/dev.jsonl --products products-lexical --policies policies-lexical --out run.jsonl
uv run python -m evals.retrieval.score --set evals/retrieval/dev.jsonl --run run.jsonl
uv run python scripts/resource_snapshot.py                                                  # startup time, memory, CPU
```

---

## Configuration

Settings are typed and come from `VAGENT_*` environment variables or a `.env` file. Nested groups use a double underscore. The full list, with comments, is in `.env.example` (development) and `deploy/vagent.env.example` (server). Only the names are shown here. Keys go in the environment or the secrets folder, never in the repository.

| Group | Variables |
| --- | --- |
| Runtime | `VAGENT_RUNTIME__ENVIRONMENT`, `UVICORN_HOST`, `UVICORN_PORT`, `WEB_CONCURRENCY` |
| HTTP | `VAGENT_HTTP__CORS_ORIGINS`, `VAGENT_HTTP__TRUSTED_PROXIES`, `VAGENT_HTTP__CLIENT_IP_HEADER`, `VAGENT_HTTP__SITE_DIR`, `VAGENT_HTTP__DOCS_DIR` |
| Text model | `VAGENT_MODEL__PROTOCOL`, `VAGENT_MODEL__ROUTE`, `VAGENT_MODEL__MODEL_ID`, `VAGENT_MODEL__BASE_URL`, `VAGENT_MODEL__API_KEY`, `VAGENT_MODEL__TOOLS`, `VAGENT_MODEL__MAX_OUTPUT_TOKENS`, `VAGENT_MODEL__PRICE_*`; backup when its provider fails: `VAGENT_FALLBACK_MODEL__*`; summaries: `VAGENT_SUMMARY_MODEL__*` |
| Database | `VAGENT_DATABASE__URL`, `VAGENT_DATABASE__POOL_SIZE`, `VAGENT_DATABASE__MAX_OVERFLOW` |
| Identity and memory | `VAGENT_IDENTITY__TOKEN_SECRET`, `VAGENT_IDENTITY__TOKEN_DAYS`, `VAGENT_MEMORY__ENABLED`, `VAGENT_MEMORY__STORE_INFERRED`, `VAGENT_MEMORY__MIN_CONFIDENCE_TO_USE`, `VAGENT_MEMORY__RETENTION_DAYS`, `VAGENT_SESSIONS__LEASE_TTL_S` |
| Retrieval | `VAGENT_RETRIEVAL__PRODUCTS_PROFILE`, `VAGENT_RETRIEVAL__POLICIES_PROFILE`, `VAGENT_RETRIEVAL__DOCS_PROFILE`, `VAGENT_RETRIEVAL__EMBEDDING_API_KEY`, `VAGENT_RETRIEVAL__VECTOR_DIR`, `VAGENT_RETRIEVAL__EMBEDDING_BUILD_*` |
| Sites and shop | `VAGENT_SITES__EXTRA_FILE`, `VAGENT_SITES__ONLY`, `VAGENT_COMMERCE__SECRETS_DIR`, `VAGENT_COMMERCE__TIMEOUT_S`, `VAGENT_COMMERCE__RETRIES`, `VAGENT_COMMERCE__REFRESH_S`, `VAGENT_COMMERCE__RECONCILE_EVERY_S`, `VAGENT_COMMERCE__WEBHOOK_MAX_BYTES`, `VAGENT_COMMERCE__EFFECT_SETTLE_S` |
| Voice (native) | `VAGENT_VOICE__ENABLED`, `VAGENT_VOICE__SITES`, `VAGENT_VOICE__API_KEY`, `VAGENT_VOICE__TICKET_TTL_S`, `VAGENT_VOICE__MAX_CONNECTIONS`, `VAGENT_VOICE__MAX_CONNECTIONS_PER_IP`, `VAGENT_VOICE__MAX_CONNECTIONS_PER_SITE`, `VAGENT_VOICE__MAX_RECONNECTS`, `VAGENT_VOICE__PRICE_*` |
| Speech (cascade) | `VAGENT_SPEECH__STT_PROVIDER`, `VAGENT_SPEECH__STT_MODEL`, `VAGENT_SPEECH__STT_API_KEY`, `VAGENT_SPEECH__STT_ENDPOINTING_MS`, `VAGENT_SPEECH__STT_UTTERANCE_END_MS` |
| WebRTC | `VAGENT_LIVEKIT__URL`, `VAGENT_LIVEKIT__BROWSER_URL`, `VAGENT_LIVEKIT__API_KEY`, `VAGENT_LIVEKIT__API_SECRET`, `VAGENT_LIVEKIT__ROOM_PREFIX` |
| Limits | `VAGENT_LIMITS__TURNS_PER_MINUTE_PER_IP`, `VAGENT_LIMITS__TURNS_PER_MINUTE_PER_SITE`, `VAGENT_LIMITS__DAILY_TURN_CAP`, `VAGENT_LIMITS__DAILY_TURN_CAP_PER_SITE`, `VAGENT_LIMITS__MAX_CONCURRENT_TURNS`, `VAGENT_LIMITS__BOOTSTRAPS_PER_MINUTE_PER_IP`, `VAGENT_LIMITS__MAX_BODY_BYTES` |
| Observability | `VAGENT_OBSERVABILITY__LOG_LEVEL`, `VAGENT_OBSERVABILITY__TURN_LEDGER_PATH`, `VAGENT_OBSERVABILITY__RESOURCE_LEDGER_PATH`, `VAGENT_OBSERVABILITY__OTLP_ENDPOINT`, `VAGENT_OBSERVABILITY__OTLP_AUTHORIZATION`, `VAGENT_OBSERVABILITY__TRACE_VISITOR_CONTENT`, `VAGENT_OBSERVABILITY__RETENTION_DAYS` |

When a site goes over a limit it gets a `429` with `Retry-After`, and the widget tells the visitor. Behind a proxy, the client IP is read from its header only for requests that come from `VAGENT_HTTP__TRUSTED_PROXIES`.

---

## Deployment

The lifecycle is **development → staging → production**. A release is a single commit, exported into its own folder and switched in as one unit. Staging gets every release first. Production gets a tagged release after staging has passed its checks.

```bash
git archive <commit> | tar -x -C /opt/vagent/releases/<commit>
deploy/release.sh /opt/vagent/releases/<commit>   # install, switch, restart, wait for ready; else roll back
```

- `release.sh` installs the release with `uv sync --frozen --no-dev` and points `current` at it. It then restarts the service and waits for `/health/ready`, whose 503 names whatever is still loading. If the new release fails to start, `current` goes back to the previous release. `--drill-fail` makes a start fail on purpose, so a rollback can be timed.
- `deploy/` contains:
  - a sandboxed, non-root systemd unit that writes only to its state folder;
  - timers for pruning old turn records, refreshing the catalog and backing up the database;
  - the settings template;
  - the PostgreSQL setup, with separate migration and runtime roles and row-level security.
- Run one worker per service (`WEB_CONCURRENCY=1`). Live voice sessions are held in the process.
- The `Dockerfile` builds the same service as a container image.

Lifecycle and branches are covered in [`docs/ENVIRONMENTS.md`](docs/ENVIRONMENTS.md); hosting notes and the operator's runbooks are in [`docs/deployment/`](docs/deployment/RUNBOOKS.md).

---

## Roadmap

Release 1 (text agent, durable state, deployment) and Release 2 (a real shop, a help site, native and cascade voice, the voice widget) are done. Release 3 (orchestration, voice execution modes, production hardening) is done.

| Phase | Goal |
| --- | --- |
| **P10** (done) | Orchestration: a router sends each turn to a role with its own context; a return request is a durable PostgreSQL workflow, measured against a LangGraph build of the same flow, which is kept as an optional backend ([ADR 0014](docs/adr/0014-orchestration.md)) |
| **P11** (done) | How voice work is executed: direct (default), a small hybrid front that delegates, or auto; a returns specialist and one step up to a stronger model, all by configuration ([ADR 0015](docs/adr/0015-voice-execution.md), [measurements](docs/phases/P11.md)) |
| **P12** (done) | Production hardening: failure drills, fallback model, admission limits, measured capacity and cost per voice minute, shared or dedicated deployment, runbooks ([P12](docs/phases/P12.md)) |

Every phase fixes its targets and evaluation set before any code is written, and ends at a numeric gate.

**Planned after P12** (not part of the current stack):

- **AWS deployment:** running the service and its database on AWS.

---

## Documentation

| Document | What it covers |
| --- | --- |
| [`docs/00_BRIEF.md`](docs/00_BRIEF.md) | Purpose, goals, non-goals |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Accepted architecture, channels, boundaries |
| [`docs/AUTHORITY.md`](docs/AUTHORITY.md) | What the agent may do, and who decides |
| [`docs/PRIVACY.md`](docs/PRIVACY.md) | What is kept about a visitor, for how long, how it is deleted |
| [`docs/HOST-CONTRACT.md`](docs/HOST-CONTRACT.md) | Embedding the widget in a site |
| [`docs/RETRIEVAL.md`](docs/RETRIEVAL.md), [`docs/DATA-CARD.md`](docs/DATA-CARD.md) | How search works, its evidence, the catalog data |
| [`docs/EVALUATION.md`](docs/EVALUATION.md) | Evaluation rubric and rules |
| [`docs/TCO.md`](docs/TCO.md) | What a turn and a deployment cost |
| [`docs/ENVIRONMENTS.md`](docs/ENVIRONMENTS.md) | Lifecycle and branches |
| [`docs/DECISIONS.md`](docs/DECISIONS.md), [`docs/LESSONS.md`](docs/LESSONS.md), [`docs/adr/`](docs/adr/) | Decisions and lessons |
| [`docs/phases/`](docs/phases/) | Phase contracts |

## License

The repository does not include a license yet.
