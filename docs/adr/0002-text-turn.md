# ADR 0002: The first text turn and how it is evaluated (P1)

- Status: accepted
- Date: 2026-09-28

## Context
P1 adds the first real model call: one user message plus client-held history in, one reply out, measured from the first request. Every later phase (context, tools, retrieval, voice) is compared against this baseline, so the turn has to be small, honest about latency and cost, and testable without a network.

## Decisions
1. **One turn service, one model port.** `TurnService` (application) runs a turn: site lookup, versioned system prompt, bounded history, model call, result, measurement record. `TextModelPort` is the only port: a real adapter per API protocol plus a deterministic fake. Adapters raise a typed `ModelError` (timeout, rate limited, unavailable, rejected, malformed) and never retry on their own; a retry would be a visible policy, not hidden SDK behaviour.
2. **Adapters by protocol, not by provider or model.** The OpenAI-compatible Chat Completions adapter serves any provider that speaks that protocol; provider and model id are settings, so switching the model is a configuration change. Model identity is recorded as provider, protocol, configured model id and the model the provider reports.
3. **Explicit adapters, no model-access framework in the runtime.** LiteLLM (SDK or gateway), aisuite, Pydantic AI and LangChain are not used in P1. One protocol is ~170 lines with exact control over streaming, timing and errors. LiteLLM becomes worth it when we need what it centralises: many providers at once, routing and fallbacks, load balancing, per-tenant budgets and rate limits, or a shared gateway with cost tracking. aisuite is suited to throwaway experiments; Pydantic AI is an agent framework, a question for the orchestration phases, not for one model call.
4. **The adapter always streams.** Every turn measures time to first visible token, generation time and total time on the path we ship. The public API still returns one JSON result; streaming to the browser is a later decision.
5. **History is held by the client in P1.** The request carries the conversation; the server stores nothing. A history policy keeps the last N messages within a character budget and always starts with a user message. The record notes how many messages were received and used. Server-side sessions arrive in P2.
6. **Prompts are versioned files.** `prompts/base_v1.md` is loaded at startup; its version and a content hash are recorded with every turn, so an edit without a new version is visible in the data.
7. **Every turn is measured.** One `TurnRecord` per turn, failed or not, in the append-only JSONL ledger: ids, prompt version and hash, model identity, history counts, tokens as reported, cost at the model's list price, latency, outcome and error kind. No message text.
8. **Evaluation: Promptfoo for the agent's golden cases.** The golden cases run through `TurnService` with the configured model via a Promptfoo python provider, with the deterministic checks as an assertion. Promptfoo is a development tool, never in the runtime path. DeepEval (pytest-style metrics, conversational test cases) overlaps with this; it may earn a place later for retrieval or conversation metrics inside pytest, but two full frameworks are not justified now. Inspect AI targets model capability and safety evaluations and is not a fit for testing one application.
9. **Comparing models is not part of this repository.** The repository evaluates the agent with whichever model is configured; choosing among models is done separately and enters here as one decision with its reason.

## Consequences
- The fake model keeps the whole test suite free of network calls and credentials; it is refused outside development.
- A second protocol is a new adapter behind the same port; nothing in the application changes. The Gemini Live adapter (D-022) was added this way: only `bootstrap.py` and the settings learned about it.
- The ledger gives cost and latency per turn from the first request; the evaluation contract (`docs/EVALUATION.md`) defines how quality is judged.
