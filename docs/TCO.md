# Cost of running the agent (TCO snapshot v1, 2026-10-31)

One deployment = one service process (one worker), a tracing backend (Phoenix, self-hosted) and a static host page,
in one small Linux container. Prices are list prices read on 2026-10-31 (sources below); recheck before relying on
them.

## What one turn costs
| Part | Per turn | How it is counted |
|---|---|---|
| Turn model (Live model, primary) | ~$0.005 without tools, ~$0.008 with a tool round (estimate) | $0.75 / 1M text input, $12 / 1M output (audio tokens); measured ~$0.0049 per golden turn (P2); tool turns carry ~5.8k input tokens (P3) |
| Query embedding (hybrid search) | < $0.00001 | ~12 tokens × $0.20 / 1M |
| Summary (text model, only when a session folds) | ~$0.0002 per summary | $0.09 / $0.36 per 1M tokens |
| Index build (all units, only when the catalog changes) | ~$0.013 per full build | 222 units, ~64k tokens × $0.20 / 1M; later starts read the cache |
| Tracing, logs, edge, TLS | $0 | self-hosted backend, tunnel, journald |

On the providers' free tiers the model and embedding lines are $0 (and the provider may use the content to improve
its products). At the daily cap of 500 turns the paid model cost would be about **$2.5–4 a day, $75–120 a month per
deployment**, which is why the cap exists.

## The machine
| Item | Measured / sized |
|---|---|
| Service memory | 80–86 MB RSS idle → 20 concurrent fake sessions; ~4 ms CPU per turn (fake model, host-local) |
| Container size | 2 vCPU, 2 GiB RAM, 15 GiB disk per deployment (service + tracing backend + store) |
| Vector index | 0.7 MB in memory and on disk for 222 units at 768 dims |
| Startup to ready | 18–22 s with the vector cache; a cold index build adds ~2.5 min at a free-tier pace |
| Marginal cost on an existing host | $0 (a share of a machine already paid for) |

### A separate small server instead (price only)
| Provider / plan | Size | Price |
|---|---|---|
| Hetzner CPX22 (shared vCPU) | 2 vCPU, 4 GB, 80 GB | €16.99 / month excl. VAT (Helsinki; IPv4 included) — one deployment |
| Hetzner CPX32 (shared vCPU) | 4 vCPU, 8 GB, 160 GB | €30.49 / month excl. VAT — both deployments |
| Gulf-region cloud (2 vCPU / 4 GB) | — | not confirmed on 2026-10-31 (no readable per-region price) |

## What limits scale first
Not the service: at 5 and 20 concurrent sessions the turns the service admitted were refused by the free-tier model
key's own short-term limit (2 of 10 and 4 of 10), while the service's per-client limit answered the rest with 429 as
designed. The next step up is a paid model key (cost above), not a bigger machine.

Sources (read 2026-10-31): Gemini API pricing (ai.google.dev/gemini-api/docs/pricing), Hetzner Cloud
(hetzner.com/cloud/regular-performance). Measurements: the P5 phase contract and its build report.
