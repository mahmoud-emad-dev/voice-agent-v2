<div align="center">

# Voice Agent V2

**A real-time website agent that talks with visitors in Arabic and English, by text or by voice, and acts on the page under rules the code enforces.**

Visitors search the shop, compare products, read policies, fill a cart and check out by talking. WooCommerce is the first kind of site; the core is general.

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
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-green?style=flat-square"></a>
</p>

<p>
  <a href="#overview">Overview</a> ·
  <a href="#see-it-work">See it work</a> ·
  <a href="#key-features">Features</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#quality">Quality</a> ·
  <a href="#repository-structure">Structure</a> ·
  <a href="#running-locally">Run locally</a> ·
  <a href="#deployment">Deployment</a> ·
  <a href="#documentation">Docs</a> ·
  <a href="#roadmap">Roadmap</a>
</p>

</div>

---

## Overview

Voice Agent V2 is one FastAPI service plus a widget that a site embeds with one script tag. Visitors type or speak in Arabic, in the site's own dialect, or in English, and the agent answers from the site's own data: its catalog, its policy and help pages, and the visitor's cart.

It is not a chatbot wrapper. The model asks for typed tools; code checks and runs them, and only verified results reach the page. Nothing changes a shop on model text alone.

Text and voice share the same tools, rules, memory and storage.

## See it work

**KITRA** is a demo electronics store with the agent on it.

<p align="center">
  <img src="docs/media/kitra-demo.gif" alt="A visitor asks for travel headphones by voice, compares two, adds one to the cart and places the order" width="100%">
</p>

### Talking to it

<table>
  <tr>
    <td width="50%" valign="top"><img src="docs/media/voice-advice.webp" alt="The agent speaking in Arabic while the iPhone it recommends is outlined on the shop page" width="100%"><br><strong>It understands the need.</strong> <em>"I film my kids running, and I want clear night shots."</em> It picks a phone for fast motion and low light, says why, and outlines it on the page.</td>
    <td width="50%" valign="top"><img src="docs/media/voice-english.webp" alt="The agent speaking in English about a Sony camera and what a Canon would add" width="100%"><br><strong>It is honest about trade-offs.</strong> <em>"What would I miss compared to the Canon?"</em> Zoom and smoother slow motion, it says, and gives the Canon's price.</td>
  </tr>
  <tr>
    <td width="50%" valign="top"><img src="docs/media/voice-bar.webp" alt="A small voice bar while three phones are on the page and the cheapest is outlined" width="100%"><br><strong>The page follows the voice.</strong> The panel folds into a small bar, and each phone is outlined as the agent gets to it.</td>
    <td width="50%" valign="top"><img src="docs/media/voice-checkout.webp" alt="The order review while the agent asks for a last confirmation" width="100%"><br><strong>Checkout by voice.</strong> It guides each step, then repeats the total and the payment method and asks before anything is ordered.</td>
  </tr>
</table>

### On a phone

<p align="center">
  <img src="docs/media/phone-start.webp" alt="The voice bar on the shop's home page" width="30%">
  &nbsp;
  <img src="docs/media/phone-browse.webp" alt="The agent speaking from a bar while a watch is outlined on the page" width="30%">
  &nbsp;
  <img src="docs/media/phone-full.webp" alt="The full voice view with three watches and their prices" width="30%">
</p>

<sub>Real conversations with the live model. The visitor's voice is synthetic, long waits are shortened, customer details are made up and nothing is charged. The store's own catalog, guides and tuned prompts are not part of this repository.</sub>

## Key features

| Area | What it does |
| --- | --- |
| **Channels** | Streamed text; native voice on Gemini Live (beta) over WebRTC or WebSocket; a speech-to-text → text → speech cascade |
| **Conversation** | Live captions, speaking over the agent, reconnects that resume, sessions that survive a restart with PostgreSQL |
| **Arabic first** | A dialect per site, Arabic-aware search, mixed Arabic/English product names, spoken rules for prices and model numbers |
| **Guided shopping** | Product view, side-by-side comparison, cart and a four-step checkout that the agent opens and explains while it talks |
| **Shop** | WooCommerce catalog sync, signed webhooks, periodic reconcile, live price and stock checks, order lookup, returns |
| **Help sites** | A second site profile answers from an Arabic/English help website and opens the right section |
| **Retrieval** | Keyword and embedding search combined, tuned per site and measured on frozen sets |
| **Orchestration** | Sends a turn to a role or specialist, can step up to a stronger model, and keeps long tasks in PostgreSQL |
| **Privacy** | Remembers only preferences the visitor stated, cleans up daily, and has a delete button in the widget |
| **Operations** | Turn and cost ledgers, OTLP traces, a fallback model, usage limits, one-commit releases with automatic rollback |

### What the agent may do

| Kind | Tools | Who makes it happen |
| --- | --- | --- |
| Read | `search_products` `get_product` `get_policy` `get_cart` `lookup_order` `check_return` `search_docs` `get_knowledge` | The model asks, the service checks |
| Page | `open_page` `show_docs_section`, product view and comparison | Allow-listed commands from verified results |
| Cart | `propose_add_to_cart` `confirm_add_to_cart` | An offer first; the visitor's click or clear yes adds it |
| Cart edits | `edit_cart` | The visitor asks; applied at once, reversible |
| Order | `fill_checkout` `review_order` `confirm_order` | Details as the visitor gives them; the order needs their click, or their yes to the summary |
| Return | `request_return` | A card first; only the visitor's click sends it |
| Memory | `remember_preference` `forget_preference` | What the visitor said, kept for that visitor only |

A confirm checks the shop again and acts at most once, whatever the clicks or retries. The shop owns the cart, prices and payment methods, and the agent never asks for card details. The full rules are in [Authority](docs/AUTHORITY.md).

## Architecture

One deployable service with clear inner boundaries. Domain and application code own the contracts; providers, frameworks and databases sit in adapters. A test checks that the core never imports them.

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

A voice turn asks for the same tools under the same rules. If the visitor speaks over the agent, playback stops and the conversation keeps only what they heard. The voice sequence is drawn in [Turn flows](docs/FLOWS.md).

### Design choices

| Choice | Why |
| --- | --- |
| The model proposes, code decides | Model text can be wrong or manipulated; authority has to be checkable |
| One modular monolith | One deploy, one transaction, and boundaries kept by tests instead of a network |
| Vector search in the process | Exact and fast at this catalog size, with no extra service to run |
| PostgreSQL row-level security | Sites stay apart in the database, not only in the code |

More in [Architecture](docs/ARCHITECTURE.md), the [decision log](docs/DECISIONS.md) and the [ADRs](docs/adr/).

## Quality

CI runs Ruff, strict mypy, more than 1,300 tests and a container that has to start and report ready. The tests include PostgreSQL 18 with the server's roles, and the real widget in headless Chrome.

Each phase fixes its targets before the code. Some results:

| What | Result | Source |
| --- | --- | --- |
| Hybrid search v1, first run on the held-out set | hit@5 0.963, MRR 0.914 | [Retrieval](docs/RETRIEVAL.md) |
| Native voice: end of speech to first sound | 1.0 s median, 1.6 s p95 | [P12](docs/phases/P12.md) |
| Typed chat on one process | 50 active visitors, p95 3.3 s (simulated model taking 1 s) | [P12](docs/phases/P12.md) |
| Database restored from a dump (200,000 messages) | 8.7 s from total loss to ready | [P12](docs/phases/P12.md) |

How it is measured is in [Evaluation](docs/EVALUATION.md); known limits are in the [backlog](docs/BACKLOG.md).

## Repository structure

```text
voice-agent-v2/
├── src/vagent/
│   ├── domain/          # sites, sessions, carts, roles (no I/O)
│   ├── application/     # turns, voice sessions, tools, retrieval, cart, memory, workflows
│   ├── adapters/        # inbound: HTTP, voice, webhooks; outbound: models, speech, shop, database
│   ├── config/          # typed settings
│   ├── observability/   # logging, turn ledger, tracing
│   └── prompts/         # versioned system prompts
├── web/                 # the widget, a test shop page, a help website
├── clients/             # WooCommerce companion plugin; minimal chat page
├── migrations/          # Alembic migrations
├── deploy/              # systemd units, install and release scripts, settings template
├── evals/               # text, tools, routing, retrieval, voice and end-to-end evaluation
├── experiments/         # the return workflow on LangGraph
├── scripts/             # fact-book builder, load smoke, resource snapshot
├── tests/               # unit, contract, PostgreSQL and browser tests
└── docs/                # design, decisions, operations, phase reports
```

## Running locally

You need [uv](https://docs.astral.sh/uv/), which installs the pinned Python (3.14). Without a database the service keeps state in memory, and without a model key it uses a fake model that echoes the message.

```bash
git clone https://github.com/mahmoud-emad-dev/voice-agent-v2.git && cd voice-agent-v2
uv sync --locked
uv run uvicorn vagent.main:create_app --factory --port 8000
```

Then, from another terminal:

```bash
TOKEN=$(curl -s localhost:8000/api/v1/widget/bootstrap -H 'Content-Type: application/json' \
  -d '{"site_id": "demo-perfume"}' | jq -r .token)
curl -s localhost:8000/api/v1/turns -H 'Content-Type: application/json' \
  -H "Authorization: Bearer $TOKEN" -d '{"message": "عندكم عود؟"}' | jq .
```

To embed the widget on a site:

```html
<script type="module" src="https://AGENT/widget/widget.js"
        data-api="https://AGENT" data-site="SITE_ID"></script>
```

[Development](docs/DEVELOPMENT.md) covers real models, PostgreSQL and the evaluations. Settings are typed `VAGENT_*` variables, listed in [Configuration](docs/CONFIGURATION.md). The page API a site implements is in the [host contract](docs/HOST-CONTRACT.md).

## Deployment

The lifecycle is **development → staging → production**. A release is one commit, exported into its own folder and switched in as a unit:

```bash
mkdir -p /opt/vagent/releases/<commit>
git archive <commit> | tar -x -C /opt/vagent/releases/<commit>
deploy/release.sh /opt/vagent/releases/<commit>   # install, check, switch, wait for ready; else roll back
```

The new release proves its settings and database schema while the old one still serves. If it does not become ready, the previous one comes back. The service runs as a sandboxed, non-root systemd unit, or as a container from the `Dockerfile`. See [Releases](docs/deployment/RELEASES.md) and the [runbooks](docs/deployment/RUNBOOKS.md).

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
| **R4** | Guided shopping by voice: product view, comparison, cart and checkout; store knowledge | Done |
| **Planned** | The service and its database on AWS; OpenAI models, directly from OpenAI, next to Gemini | Next |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © 2026 Mahmoud Emad
