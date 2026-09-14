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
