# Voice Agent V2 — Project Brief

## Purpose
Build a stable, understandable, production-shaped AI website agent platform with voice as a first-class channel. Commerce is the first deep profile, while the core should also support documentation, LMS/education, service/booking and other site types without forking the core.

## Primary goals
- One coherent application/domain core shared across text, native realtime voice, cascade voice and later hybrid/specialist topologies.
- Strong context, retrieval, tools/actions, memory/state, UI interaction and authority design.
- Provider/model flexibility without flattening provider strengths into one lowest-common-denominator abstraction.
- Arabic-first evaluation, especially Egyptian/Gulf/MSA/code-switch and product/entity accuracy.
- Measured decisions: quality, latency, cost, CPU/RAM, storage, network and concurrency.
- Clean enough to explain, maintain and extend personally; production-shaped without enterprise overengineering.

## Product behavior
The website visitor should experience one continuous session and history regardless of which internal model/provider/lane answered a turn. Internal traces record the actual execution path (text model, native live model, cascade, specialist, etc.).

## V2-FULL means
A deployed, reproducible, observable, recoverable and costed system with proven text + tools + retrieval + state + real backend + voice + selected orchestration, with security/capacity evidence and clear deployment modes.

## Non-goals unless measured need appears
- microservices for their own sake
- Kubernetes
- Redis/queues before a bottleneck proves the need
- autonomous agent swarms
- GraphRAG by default
- every commerce platform
- a full SaaS admin/billing product

## Working principle
Each phase proves one capability and measures it. Code, tests and measured evidence are the implementation truth.
