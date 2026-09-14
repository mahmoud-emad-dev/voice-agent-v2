# Decision log

One line per decision. Larger decisions get an ADR under `docs/adr/`.

| ID | Date | Decision | Why | Revisit when |
|---|---|---|---|---|
| D-001 | 2026-09-14 | The project is named **Voice Agent V2**. "Website agent" describes the core architecture, not the repo. | Avoid naming drift between repo, environments and docs. | Only on an explicit rename. |
| D-002 | 2026-09-14 | Lifecycle is `development -> staging -> production`. Reference snapshots and experiments live outside it. | Keeps old snapshots apart from the delivery path. | If the lifecycle changes. |
| D-003 | 2026-09-14 | The phase plan is the blueprint; code, tests and measured evidence are the implementation truth. | Earlier plans carried SDK assumptions that proved wrong. | Never; working rule. |
| D-004 | 2026-09-14 | Feature docs (`spec.md`, `plan.md`, `tasks.md`) only when a feature spans several tasks or has real design choices. | Keeps continuity without process overhead. | If coordination needs grow. |
| D-005 | 2026-09-14 | The shared core does not force native realtime through the same turn function as text. | Realtime protocols may need their own session/coordinator; business rules, state, authority and tools stay shared. | If a simpler unified path proves itself. |
