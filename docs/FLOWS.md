# How a turn flows

The whole system, then two sequences: a typed turn and a spoken one. The boundaries behind them are in
[ARCHITECTURE.md](ARCHITECTURE.md); what each step may do is in [AUTHORITY.md](AUTHORITY.md).

```text
TEXT            -> text turn orchestration -------------┐
CASCADE: STT    -> text turn orchestration -> TTS ------|-> shared application/domain core
NATIVE REALTIME -> realtime session / coordinator ------|   tools, state, retrieval, authority, events
```

## The system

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

## A text turn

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

A cart add goes one step further. The model may only *propose* it. The widget shows the exact terms, and the visitor confirms by a click (`POST /cart/proposals/{id}/confirm`) or a clear yes in the next turn; the service checks price and stock again before it adds the item. Each confirm acts at most once.

## A voice turn (native lane)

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
