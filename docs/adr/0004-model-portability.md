# ADR 0004: Model portability evidence after the context contract (P2)

- Status: accepted (evidence); the base-model decision was updated on 2026-10-08 (below, D-037)
- Date: 2026-10-07

## Context
P2 changed what every model receives: a behaviour contract, a site profile, a summary and server-held recent turns, all assembled by one context contract (ADR 0003). Before tools and retrieval add more, we need to know whether that contract is portable: does the same prompt, context policy and site profile work across models and protocols without per-model rewrites, and where does it not? ADR 0002 keeps model selection outside this repository; this record is the evidence the agent produced, not a model catalogue.

## What was compared
Golden v1 (52 multi-turn cases, two demo shops, all drafts) through `TurnService` with the same prompts (`base_v2`, `site_v1`, `summary_v1` for the summaries in the runs), context policy `ctx_v1` and checks, on two protocols and four models: the baseline (an OpenAI-compatible text model, D-021), a larger OpenAI-compatible text model with low reasoning effort, and two realtime voice models answering text turns in the live lane (D-022). One run per model; deterministic checks only; replies stored.

| model | lane | pass | time to first text p50 / p95 | total p50 / p95 | mean cost per turn |
|---|---|---|---|---|---|
| baseline text model | text | 49/52 | 0.29 / 2.2 s | 0.46 / 2.5 s | $0.00014 |
| larger text model | text | 41/52 | 0.39 / 0.80 s | 0.59 / 1.1 s | $0.00012 |
| voice model, newer | live | 49/52 | 1.07 / 1.56 s | 10.5 / 16.8 s | $0.0054 |
| voice model, older | live | 50/52 | 1.27 / 1.77 s | 2.5 / 4.6 s | $0.0047 |

Live totals include the full spoken reply and its audio tokens; they are not comparable to text latency (D-022).

## Findings
1. **The contract is portable.** Every model ran the same prompt and context with no code change, no overlay and no call errors. Injection (6/6), session isolation (3/3) and long-context recall (5–6/6) held on all four models; continuity questions ("the second one", corrections, topic return) passed on all of them.
2. **Remaining failures are grounding, not context.** The baseline's three failures are an invented duration, an invented charging figure and a budget not restated; the voice models' failures are an invented capacity figure and a reply that names no product. The larger text model invents prices and specifications in 7 of 52 replies and writes long markdown lists; grounding needs data the service supplies (retrieval, P4), not more prompt.
3. **An overlay fixed formatting, not grounding.** For the larger text model, a short formatting overlay (plain text, one to three sentences) removed every length and style failure (style 1/3 → 3/3) but invented numbers stayed (9 of 52 replies), for 43/52. It was not kept: the model is not the baseline, and its weakness is one no overlay should try to fix. The portability cost of that model is an overlay plus a grounding gap.
4. **Two prompt defects were shared by all models and fixed in the canonical prompt, not in overlays.** The English summary translated an ambiguous Arabic scent word wrongly in 2 of 3 runs (`summary_v2` keeps such names in the chat's script; 0 of 3). The site profile's "primary language" line made the baseline answer an English greeting in Arabic in 5 of 5 runs, a regression from P1 (`site_v2` describes the audience and says the reply language follows the visitor; 5 of 5 in English). With `site_v2`: the English greeting is answered in English on both text models (5 of 5 and 3 of 3, from 0); the newer voice model passes golden v1 50/52 (from 49/52); the eleven language and dialect cases score the same on the larger text model with either version (9/11, one run each). Golden v0 on the baseline with `base_v2` and `site_v1` was 37/40 (P1: 39/40 with `base_v1`): one known over-strict check, this greeting, and one reply with too many questions that passed 5 of 5 on repeat. A full baseline rerun with `site_v2` is still to do: the provider's daily token limit for the model had been reached.
5. **A voice model must not write the summary.** Summaries from the text models took 0.3–0.7 s (p50) and about $0.0002; from the voice models 16–20 s (p50, up to 27 s) and about $0.011, because the model speaks the summary and its output is billed as audio. The summary runs before the turn that triggers it, so that turn waited as long. With a live-lane turn model the summary model is configured as a text model (`VAGENT_SUMMARY_MODEL__*`).
6. **Token estimate.** `chars_v1` against reported input tokens: baseline +7.9 % mean (max 11.6 %), larger text model +6.3 % (8.4 %), newer voice model +2.7 % (5.0 %), older voice model −32 % (−35 %): that model counts about 1.5 times as many input tokens for the same text. The estimate is conservative for three of the four; budgets are far below every window, so no per-model correction is added yet; each record keeps both numbers.
7. **Prompt caching** was reported only by the larger text model's route (19 of 52 turns, about 770 of 910 input tokens, roughly the static prefix). The baseline and the voice models reported none; their profiles stay `unknown`.

## Decision
- The baseline model is unchanged. The evidence favours keeping it: the best text pass rate at the lowest latency, no overlay. Changing it remains the owner's decision (D-021).
- The canonical prompt fragments move to `site_v2` and `summary_v2`; earlier versions stay for reproducing earlier runs.
- No overlay exists at the end of P2.
- With a live-lane turn model, a text model writes the summary.

## Consequences
- Grounding is the main quality gap on every model and is P4's job; golden v1 keeps measuring it.
- A model whose output is audio is described as such by its profile (`output = audio_transcript`); work that needs text from a model (summaries, later classification) uses a text profile.
- The comparison is one run per model with draft cases and an uncalibrated judge; it supports "portable, no overlay needed", not a ranking of close models.

## Update 2026-10-08: the base model is the Live pair (D-037)
Both Live models were rerun on golden v1 with `site_v2`: 50/52 each, no call errors, usage reported on every turn.

| model (live lane, `site_v2`) | pass | first text p50 / p95 | whole reply p50 / p95 | reply length p50 | cost per turn |
|---|---|---|---|---|---|
| older Live model | 50/52 | 1.27 / 1.77 s | 2.5 / 4.6 s | 106 characters | $0.0047 |
| newer Live model | 50/52 | 1.04 / 1.39 s | 10.9 / 16.1 s | 141 characters | $0.0054 |

- The base is the Live pair, not the text model: the text model's provider caps tokens per day (a full golden run plus probes reached it), the Live models do not at our volume, and the voice channel will use a Live model anyway.
- The older model is primary: equal on golden v1, ahead on golden v0 (39/40 vs 37/40), shorter replies (the P1 finding that the newer one talks long still holds), and cheaper. The newer model reaches its first words about 0.2 s sooner and is the fallback; the voice phase re-checks the order on spoken quality and first-audio latency.
- Fallback is a configuration switch to the second model. Automatic failover would be an explicit, visible policy with its own decision, not a hidden retry.
- Both remaining failures of the primary are a grounding gap (an invented power-bank capacity) and a reply with two questions; neither needs an overlay.
- The older model counts about 1.5 times as many input tokens as the estimate (finding 6), so its context budgets are read against reported counts.
- Summaries with a Live turn model still need a text summary model (D-035); which one is open.
