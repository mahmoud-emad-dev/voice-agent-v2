# How a turn flows

Two sequences: a typed turn and a spoken one. The boundaries behind them are in
[ARCHITECTURE.md](ARCHITECTURE.md); what each step may do is in [AUTHORITY.md](AUTHORITY.md).

```text
TEXT            -> text turn orchestration -------------┐
CASCADE: STT    -> text turn orchestration -> TTS ------|-> shared application/domain core
NATIVE REALTIME -> realtime session / coordinator ------|   tools, state, retrieval, authority, events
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

A cart add goes one step further. The model may only *propose* it. The widget shows the exact terms, and the visitor's confirm goes to `POST /cart/proposals/{id}/confirm`, where the service checks price and stock again before it adds the item. Each confirm acts at most once.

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
