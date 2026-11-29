# ADR 0014: Routed role contexts and one durable workflow (P10)

- Status: accepted
- Date: 2026-11-29
- Evidence: `evals/routing/` (routing_v0 dev and held-out), `evals/workflows/returns_v0.yaml`,
  `tests/test_routing.py`, `tests/test_returns_workflow.py`, `tests/test_returns_tool.py`,
  `tests/test_browser_returns.py`, `experiments/langgraph_returns/`

## Context
One `TurnService` answered every turn with one prompt and every tool. Two questions: does a
smaller context per kind of request (a role) keep quality while sending less, and does a
consequential flow that waits for the visitor (a return request) need a workflow framework,
or is a PostgreSQL row enough? The return flow was built twice behind one `WorkflowPort` to
answer the second question with tests instead of opinion.

## Decision
- **A role is a context slice, not an agent.** `RoleProfile` = prompt + tool subset + model
  tier. A commerce site has `sales` and `support`; `general` is the single agent (all tools,
  full prompt) for greetings, mixed or unclear messages. Session, memory, retrieval, commerce,
  authority and effects are shared by all three. A help site has one role, so it is never
  routed. A call to a tool outside the role is refused as an unknown tool.
- **Rules, then the previous role, then general.** Arabic and English patterns decide; a
  follow-up they cannot place keeps the previous turn's role; anything else is `general`.
  Routing a served turn never costs a model call. `router.mode` is `off` by default and a
  deployment opts in with `rules`: the runs so far show less context and fewer tools per turn,
  not better or worse answers ([P10](../phases/P10.md)). `small_model` exists for measurement only: classifying by
  model scored lower than the rules (0.952 against 0.975) at 1.9 s a message.
- **Native voice stays one agent.** A Live session keeps one prompt and its tools; re-routing
  it would mean a new provider session per role change. Text and cascade turns are routed.
- **Plain PostgreSQL is the default for the simple durable workflows proven so far.** One
  `workflows` row per return request (RLS by site, deleted with the visitor): validate,
  propose, wait for the click, revalidate, effect, receipt. For this flow it is the measured
  winner.
- **LangGraph stays an optional backend for more complex workflows**, where measured needs
  (branching, pause and resume, long-running or coordinated work) justify it. The adapter, its
  tests and the measurement are kept working in `experiments/langgraph_returns` behind the same
  `WorkflowPort`, in a dependency group the default runtime does not install. Taking it up
  again means wiring that adapter, not rebuilding the workflow.
- **Only the visitor's click sends a return.** `request_return` is a proposal like the cart
  offer: it shows a card; `POST /api/v1/returns/{id}` with the visitor token and an
  idempotency key is the only way to the effect. Returns are on only for sites with
  `returns_window_days` on a shop that records them (not WooCommerce today).

## How an effect stays single
1. A click claims the row under a lock; a second click sees the claim and changes nothing.
2. The shop is asked again whether the return is still allowed. No answer is not a refusal:
   the claim is given back and the visitor may press again.
3. One write records the effect as pending and renews the claim. It matches only while this
   click still holds the claim; otherwise the click stops here.
4. The shop is asked once, with the workflow's id as the idempotency key.
5. No answer leaves the request pending. Recovery (at startup, then at every settle period,
   or on the next click) reads the shop back for that id first. It sends again, under the same
   id, only when the shop holds no such return and the order still allows it.

## What LangGraph gave and did not give
| | plain PostgreSQL | LangGraph 1.3 + Postgres checkpointer |
|---|---|---|
| returns_v0 (22 scenarios) | 22/22 | 22/22 |
| duplicate effects (incl. racing clicks and lost answers) | 0 | 0, only with our advisory lock per workflow |
| crash before/after the effect, then restart | recovered | recovered (thread re-run from the effect step) |
| tenant isolation | RLS on the row | none on checkpoint tables: scope kept in state and checked in code |
| order proof after the end | dropped | stays in the checkpoints |
| rows / bytes per workflow (happy path) | 1 / 576 B | 46 / 14.8 KB |
| confirm latency p50 / p95 (20 runs, shared host) | 81 / 110 ms | 142 / 193 ms |
| code | 373 lines + 73-line migration | 355 lines |
| dependencies | none new | 27 packages, ~1.3 s more import time |

It gives a persisted step history and `interrupt()`/resume. It does not notice that an
approval arrived, serialise two clicks, isolate tenants, drop personal data at the end, or
make the effect idempotent: those were ours on both engines.

## Where each one applies
This compares two engines on one short flow, on a small demo shop with one model provider. It
does not show that a status column should replace graph orchestration in every production
workload.

| | simple deployment or workflow (the default) | higher-complexity workflow (possible later) |
|---|---|---|
| path | deterministic router, role context and tools, shared application core, ordinary service call | router, role or specialist, a coordinator, then the same application core |
| state | PostgreSQL, only where it must outlive the request | an optional graph backend for branching, pause and resume, longer-lived state |
| authority | the application's | the same: no layer adds any |

If a graph backend is used, it checkpoints only what needs durability: waits for a person,
long-running work, multi-step branches, recovery after a restart, coordinated sub-workflows.
Ordinary turns and simple transitions stay plain calls.

**What would call for more orchestration.** Not the size of the catalog: retrieval reduces
thousands of products to a few pieces of evidence either way. What counts is the number and
variety of business capabilities and tools, workflow depth and branching, how long state
lives, concurrent or background work, distinct reasoning domains, authority boundaries,
escalation, and long-running tasks.

**Left open for P11.** A simple request takes the role path above. A specialist for complex
requests, a direct or delegated path for real-time voice, and escalation to a stronger model
can each be added in front of the same core; `RoleProfile` (with its model tier) and
`WorkflowPort` are the seams. P11 measures whether and when each is worth it.

**Authority never grows.** Single agent, role, specialist, graph, voice front or stronger
model: the model proposes, the application validates, the visitor confirms where required, the
application revalidates, the effect is idempotent, a receipt records it.

## Consequences
- One more table and migration (0009); one more session column (0008, the current role).
- Turn records carry role, route source and cue, routing time and model tier, so routing
  errors and savings are visible per turn.
- A new shop tool must be placed in a role: a test fails until it is.
- Real-store returns are backlog: WooCommerce has no return-request object and refunds are a
  money effect needing a write key.

## Revisit when
A flow needs several branches or waits, human hand-offs, background coordination, or replay of
history that a row's status cannot express; or a second consequential flow shows the plain
engine repeating itself. Then measure the LangGraph adapter on that flow.
