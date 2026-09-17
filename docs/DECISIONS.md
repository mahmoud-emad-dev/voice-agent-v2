# Decision log

One line per decision. Larger decisions get an ADR under `docs/adr/`.

| ID | Date | Decision | Why | Revisit when |
|---|---|---|---|---|
| D-001 | 2026-09-14 | The project is named **Voice Agent V2**. "Website agent" describes the core architecture, not the repo. | Avoid naming drift between repo, environments and docs. | Only on an explicit rename. |
| D-002 | 2026-09-14 | Lifecycle is `development -> staging -> production`. Reference snapshots and experiments live outside it. | Keeps old snapshots apart from the delivery path. | If the lifecycle changes. |
| D-003 | 2026-09-14 | The phase plan is the blueprint; code, tests and measured evidence are the implementation truth. | Earlier plans carried SDK assumptions that proved wrong. | Never; working rule. |
| D-004 | 2026-09-14 | Feature docs (`spec.md`, `plan.md`, `tasks.md`) only when a feature spans several tasks or has real design choices. | Keeps continuity without process overhead. | If coordination needs grow. |
| D-005 | 2026-09-14 | The shared core does not force native realtime through the same turn function as text. | Realtime protocols may need their own session/coordinator; business rules, state, authority and tools stay shared. | If a simpler unified path proves itself. |
| D-006 | 2026-09-17 | Modular monolith with hexagonal-lite dependency direction; inbound/outbound adapter folders; a folder exists only with real code ([ADR 0001](adr/0001-foundation.md)). | Keeps provider and framework code at the edges without ceremony for layers that have no code yet. | When a second deployable is justified by evidence. |
| D-007 | 2026-09-17 | One pydantic-settings boundary (`VAGENT_`, `__` nesting) is the only reader of the environment; host and port stay on the uvicorn command line. | Typed, validated config in one place; one source for the listen address. | If the service starts itself without uvicorn's CLI. |
| D-008 | 2026-09-17 | `create_app()` is the composition point in P0; `bootstrap.py` arrives in P1 with the first port and adapters. | Nothing to wire yet; a bootstrap module now would be empty ceremony. | P1. |
| D-009 | 2026-09-17 | Logs are JSON only, in every environment, rendered by `structlog`; stdlib and library loggers share the same formatter, and request (later turn/session) context is bound with `structlog.contextvars`. | One machine-readable shape everywhere; context binding without passing ids around; less custom code than a hand-written formatter. | If log volume or a collector needs a different format. |
| D-010 | 2026-09-17 | P0 measures runtime resources only; turn traces and model cost start in P1. The dependency-direction import test is also deferred until real boundaries exist. | Model-level records need a model call; an import test would only check empty folders today. | P1. |
| D-011 | 2026-09-17 | Resource snapshots go to a local JSONL ledger that is not committed; each record carries the measured commit SHA and its commit time. | Measurements depend on the machine; tying them to commits keeps them comparable. | When a shared benchmark store or CI benchmarks exist. |
