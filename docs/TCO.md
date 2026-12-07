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

## P7: a synchronized shop and a help site (2026-11-11)
| Item | Measured | Note |
|---|---|---|
| Catalog sync | full 1.5–1.7 s, poll 1.3–1.4 s for 16 products (6–7 requests) | timer every 5 min, oneshot unit, pool 1+1; reconcile hourly |
| Store calls on the turn path | live offers p50 332 / p95 658 ms (5 items); revalidation p50 507 / p95 804 ms | one Store API request per tool result |
| Cart effect | add-item p50 185 / p95 324 ms; cart read p50 130 ms | per confirm: one read, one add |
| Storage | 13.8 kB of rows per 16-product tenant; 0004 tables 280 kB with indexes | grows with products; sync runs (288 a day, ~110 bytes each) and finished webhook deliveries are pruned after the log retention (30 days) |
| Indexes | products 3 ms to rebuild, help pages 18 ms to import and index | in process; no vector database (D-076) |
| Memory | measuring process 136 MiB max RSS (sync, latency loops, stress) | the API adds one catalog and index per commerce site |
| Model cost | per task ~2.3 model calls and 1.3 tool calls; per successful task $0.0118 (shop) and $0.0064 (help) at list price | free tier in the measurements |

No new machine or service: the sync and the help site fit in the existing deployment.

## P8: native voice (2026-11-14)
| Item | Measured | Note |
|---|---|---|
| Model cost | ≈ $0.075 per minute of continuous talking at list price (staging, one 4.3-minute conversation); $0.028 per session minute in the clip runs (mostly pauses and short answers) | superseded by P12 below for calls longer than about a minute; a 3-minute conversation ≈ $0.23; audio tokens from the provider's usage metadata; free tier in the measurements |
| Bandwidth | browser ↔ server ~470 kbit/s, server ↔ provider ~620 kbit/s per open conversation | PCM both ways, no compression |
| CPU | ~4 s per session minute (measuring process, including its own resampling) | one core holds well over ten conversations |
| Memory | 80 MiB peak RSS for the measuring process | a conversation adds buffers of a few hundred kB |

No new machine or service: voice runs in the same API process (one worker), capped at 4 connections by default.

## P9: cascade, app-owned barge-in and WebRTC (2026-11-20)
| Item | Measured | Note |
|---|---|---|
| LiveKit server | ~40 MiB idle; +~20 MiB and 6–8 % of a core per room; ~45 kbit/s per audio leg (Opus) | one room at a time, development host; a 2 vCPU / 1 GiB machine holds the server with room to spare |
| API with the agent in process | +~20 MiB and +22–30 % of a core per WebRTC room against the voice socket (Opus, resampling) | same harness for both; the native model's own leg is as in P8 |
| Cascade on challenger providers | ≈ $0.058 per minute of agent speech at list prices (text model ≈ $0.006, text-to-speech ≈ $0.0053, speech-to-text ≈ $0.0003 per turn) | estimate from one run of 23 turns; a different basis from P8's $0.075 per talking minute; free tiers in the measurements; not for visitors |
| Voice on public sites | none by default | public defaults to text; voice is an opt-in beta per site (D-089) |

No new database pool: the agent runs in the API process (D-090). The LiveKit server is one more small service.

## P12: cost per voice minute, by architecture
List prices read on 2026-12-18; a 5-minute session, 10,000 minutes a month, one shared machine at EUR 12.70 a month
(public price, invoice not checked). One measured session per row, so differences under about 10 % are noise. The
native rows are a range because the provider reports part of its input tokens without saying whether they are text or
audio; the middle figure counts them as text, as the ledger does.

| Architecture | $ per session-minute | Range (model cost only) | Small client, 1,000 min | Medium, 10,000 | Higher traffic, 100,000 |
|---|---|---|---|---|---|
| Native direct | 0.161 | 0.097–0.358 | $174 | $1,607 | $15,993 |
| Hybrid | 0.147 | 0.089–0.326 | $161 | $1,471 | $14,640 |
| Hybrid + specialist | 0.139 | 0.085–0.311 | $152 | $1,389 | $13,813 |
| Strong tier on every delegated task | 0.143 | 0.100–0.297 | $157 | $1,432 | $14,246 |
| Cascade, self-hosted LiveKit | 0.020 | – | $33 | $197 | $1,895 |

- **A native minute gets dearer as the session goes on:** the provider bills the whole conversation again on every
  turn. Direct costs about $0.07 in the first minute and averages $0.25 a minute over ten. P8's $0.075 therefore holds
  only for about the first minute of an active conversation.
- 88 % of a 5-minute direct session is input: the earlier conversation, the instructions and the tool definitions.
- Cascade per minute: text-to-speech $0.0085, speech-to-text $0.0071 (silence is billed too), text model $0.0026. P9's
  $0.058 was per minute of agent speech, not per session minute. Its production speech-to-text has not been tested.
- Hybrid saves money in short sessions with a fast text model. Over ten minutes it cost the same as direct.
- Tools have no fee of their own; their definitions and extra model calls are in the model cost. Search adds less than
  $0.00001 a minute. Re-indexing one changed product costs about $0.00007.
- The machine is $0.0149, $0.0015 and $0.0007 a minute at the three volumes; the last one assumes five machines.

| Capacity of one API process | Result |
|---|---|
| Voice over LiveKit | 4 sessions pass with a simulated provider, 6 fail; plan 2 with the real native model (estimate) |
| Text | 50 active users without errors (simulated model); 100 also passed on a quiet machine, with all 6 database connections in use |
| Voice over the plain WebSocket | 20 sessions pass with a simulated provider, the top step tested |

Ways to spend less: restarting the voice session from stored text every few turns (-31 to -44 % in one trial; needs an
application change, 2 of 13 turns went unanswered in that trial). A small provider context window saves 34 %, but it must
not be used alone: after 18 turns the agent had forgotten all five facts the visitor gave, an allergy included, while the
same conversation without the window recalled all five.
