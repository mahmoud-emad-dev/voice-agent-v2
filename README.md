<div align="center">

# Voice Agent V2

**A real-time website agent that talks with visitors in Arabic and English, by text or by voice, and acts on the page under rules the code enforces.**

<p>
  <img alt="Python 3.14" src="https://img.shields.io/badge/Python-3.14-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-async%20API-009688?style=flat-square&logo=fastapi&logoColor=white">
  <img alt="Pydantic v2" src="https://img.shields.io/badge/Pydantic-v2-E92063?style=flat-square&logo=pydantic&logoColor=white">
  <img alt="PostgreSQL 18" src="https://img.shields.io/badge/PostgreSQL-18-4169E1?style=flat-square&logo=postgresql&logoColor=white">
  <img alt="SQLAlchemy and Alembic" src="https://img.shields.io/badge/SQLAlchemy%20%2B%20Alembic-2.1-D71F00?style=flat-square&logo=sqlalchemy&logoColor=white">
</p>
<p>
  <img alt="Gemini Live" src="https://img.shields.io/badge/Gemini%20Live-native%20voice-4285F4?style=flat-square&logo=googlegemini&logoColor=white">
  <img alt="LiveKit WebRTC" src="https://img.shields.io/badge/LiveKit-WebRTC-1F1F1F?style=flat-square&logo=livekit&logoColor=white">
  <img alt="WebSockets" src="https://img.shields.io/badge/WebSockets-realtime-0A66C2?style=flat-square">
  <img alt="OpenRouter" src="https://img.shields.io/badge/OpenRouter-model%20APIs-6566F1?style=flat-square&logo=openrouter&logoColor=white">
  <img alt="LangGraph" src="https://img.shields.io/badge/LangGraph-optional%20workflows-1C3C3C?style=flat-square&logo=langgraph&logoColor=white">
  <img alt="WooCommerce" src="https://img.shields.io/badge/WooCommerce-REST%20%2B%20webhooks-96588A?style=flat-square&logo=woocommerce&logoColor=white">
</p>
<p>
  <img alt="structlog" src="https://img.shields.io/badge/structlog-JSON%20logs-4B5563?style=flat-square">
  <img alt="OpenTelemetry" src="https://img.shields.io/badge/OpenTelemetry-OTLP%20traces-425CC7?style=flat-square&logo=opentelemetry&logoColor=white">
  <img alt="Docker" src="https://img.shields.io/badge/Docker-image-2496ED?style=flat-square&logo=docker&logoColor=white">
  <a href="https://github.com/mahmoud-emad-dev/voice-agent-v2/actions/workflows/ci.yml"><img alt="GitHub Actions" src="https://img.shields.io/badge/GitHub%20Actions-CI-2088FF?style=flat-square&logo=githubactions&logoColor=white"></a>
</p>
<p>
  <img alt="uv" src="https://img.shields.io/badge/uv-locked-DE5FE9?style=flat-square&logo=uv&logoColor=white">
  <img alt="Ruff" src="https://img.shields.io/badge/lint-Ruff-FCC21B?style=flat-square&logo=ruff&logoColor=black">
  <img alt="mypy strict" src="https://img.shields.io/badge/types-mypy%20strict-2A6DB2?style=flat-square">
  <img alt="pytest" src="https://img.shields.io/badge/tests-pytest-0A9EDC?style=flat-square&logo=pytest&logoColor=white">
  <a href="LICENSE"><img alt="License MIT" src="https://img.shields.io/badge/license-MIT-green?style=flat-square"></a>
</p>

<p>
  <a href="#overview">Overview</a> ·
  <a href="#key-features">Features</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="#roadmap">Roadmap</a>
</p>

</div>

---

## Overview

Voice Agent V2 is one FastAPI service plus a widget that a site embeds with one script tag. Visitors type or speak; the agent searches the shop, compares products, answers from the site's policies and help pages, opens pages and proposes cart adds. A WooCommerce shop is the first site profile and a help website is the second. The core is general.

It is not a chatbot wrapper. The model asks for typed tools, deterministic services check and run them, and only verified results reach the page. Nothing changes a shop on model text alone: a cart add needs the visitor's own confirm, and the service checks price and stock again before it acts.

## Key features

- **Text and voice on one core.** Streamed text, native voice on Gemini Live (beta) and a speech-to-text → text → speech cascade share the same tools, rules, retrieval, memory and storage.
- **Arabic first.** Saudi Arabic by default, full English, and mixed Arabic/English product names.
- **Real conversations.** Voice over WebRTC (LiveKit) or a WebSocket, with live captions, interruption and reconnects that resume.
- **Safe actions.** Typed tools scoped to the site, allow-listed page commands, and effects that only the visitor can confirm. See [Authority](docs/AUTHORITY.md).
- **Real shop data.** WooCommerce catalog sync, signed webhooks, the shopper's own cart, and order lookup with proof.
- **Retrieval you can measure.** Arabic-aware lexical search and embeddings joined by rank fusion, scored on frozen sets. See [Retrieval](docs/RETRIEVAL.md).
- **Orchestration where it earns its place.** Turns can be routed to a role or a specialist, and return requests run as durable PostgreSQL workflows, with an optional [LangGraph build](experiments/langgraph_returns/README.md) of the same flow ([ADR 0014](docs/adr/0014-orchestration.md)).
- **Isolation and privacy.** Row-level security per site, opt-in memory, retention limits, and deletion from the widget. See [Privacy](docs/PRIVACY.md).
- **Visible cost and latency.** Every turn records its model, timings, tokens and list price, with JSON logs and OTLP traces. See [Cost](docs/TCO.md).

## Architecture

A modular monolith: domain and application code own the contracts, providers and databases sit in adapters, and a test checks the direction of the imports.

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

[Architecture](docs/ARCHITECTURE.md) explains the boundaries, [How a turn flows](docs/FLOWS.md) follows a text and a voice turn step by step, and the [decisions](docs/DECISIONS.md) and [ADRs](docs/adr/) record why.

## Quick start

You need [uv](https://docs.astral.sh/uv/), which installs the pinned Python (3.14). No database or model key is needed: state stays in memory and a fake model echoes the message.

```bash
git clone https://github.com/mahmoud-emad-dev/voice-agent-v2.git && cd voice-agent-v2
uv sync --locked
uv run uvicorn vagent.main:create_app --factory --port 8000
curl localhost:8000/health/ready        # in another terminal
```

[Development](docs/DEVELOPMENT.md) covers real models, the widget on a test shop, PostgreSQL, tests and evaluations. To put the widget on a site, see the [host contract](docs/HOST-CONTRACT.md).

## Documentation

| Topic | Documents |
| --- | --- |
| Design | [Brief](docs/00_BRIEF.md) · [Architecture](docs/ARCHITECTURE.md) · [Turn flows](docs/FLOWS.md) · [Authority](docs/AUTHORITY.md) · [Privacy](docs/PRIVACY.md) |
| Build and run | [Development](docs/DEVELOPMENT.md) · [Configuration](docs/CONFIGURATION.md) · [Host contract](docs/HOST-CONTRACT.md) |
| Operate | [Environments](docs/ENVIRONMENTS.md) · [Releases](docs/deployment/RELEASES.md) · [Runbooks](docs/deployment/RUNBOOKS.md) · [Portability](docs/deployment/PORTABILITY.md) |
| Evidence | [Evaluation](docs/EVALUATION.md) · [Retrieval](docs/RETRIEVAL.md) · [Data card](docs/DATA-CARD.md) · [Cost](docs/TCO.md) · [Phase reports](docs/phases/) |
| History | [Decisions](docs/DECISIONS.md) · [ADRs](docs/adr/) · [Lessons](docs/LESSONS.md) · [Backlog](docs/BACKLOG.md) |

## Roadmap

Done: the text agent, durable state, a real shop and a help site, native and cascade voice, orchestration, and production hardening ([phase reports](docs/phases/)).

Planned, not in the current stack:

- **AWS deployment:** the service and its database on AWS.
- **OpenAI models, directly from OpenAI**, next to Gemini.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Report security problems as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE) © 2026 Mahmoud Emad
