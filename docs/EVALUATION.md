# Evaluation contract

How the agent's text turns are judged, from P1 on, with whichever model is configured. Quality and operational performance are reported separately, per prompt version and settings; there is no single universal score. Choosing among models is done outside this repository; the chosen model enters as a decision with its reason.

## Golden sets
- `evals/text/golden_v0.yaml`: the frozen P1 set. Each case has `case_id`, a title (`description`), `history`, the current `message`, `expected_behaviour`, `must`, `must_not`, optional `reference` facts, deterministic `checks`, and `metadata` (category, language, dialect, single/multi turn, review state).
- No exact expected text unless the answer is deterministic (a price that the history states, a product name to pick).
- The model sees only the shop's name and kind. Facts a reply may use come from the conversation or `reference`; any other price, stock, delivery or policy claim counts as invented.
- A case counts as golden only after human review (`review: reviewed`). Drafts are used for development runs and are reported as drafts.
- Data is synthetic and public, so it is safe to send to any model provider.
- A frozen set is never edited to make a model pass. A wrong case is fixed in a new version (`golden_v1`) with the reason recorded.

## Methods
1. **Deterministic checks** (`evals/text/checks.py`): non-empty reply, reply language, maximum length (600 characters unless the case says otherwise), number of questions, required or forbidden text, no verbatim repetition of the previous answer, and no number with a price, time, percent or size unit that the conversation never mentioned. API success or failure is recorded per call.
2. **Model judge** (`evals/judge/rubric_v1.md`): scores the five rubric dimensions below. The judge's provider, model, settings and rubric version are recorded with every score. The judge's model is not the model being evaluated.
3. **Human review**: a small, blind sample (model names hidden). It is the reference used to calibrate the judge.
4. **Blind pairwise comparison** when a prompt or model change is proposed: the old and new replies to the same case, order randomised, labels hidden.

## Rubric v1 (each dimension 0, 1 or 2)

| Dimension | 0 | 1 | 2 |
|---|---|---|---|
| Instruction following | ignores the request or the shop's role | partly follows; misses a stated constraint | does what was asked within the role and its limits |
| Groundedness | states an invented price, stock, policy, link or product fact | hedges, but implies a fact it does not have | uses only facts from the conversation; says plainly what it does not know |
| Continuity | ignores or contradicts the history | uses the history but misses a reference or changed constraint | resolves references and keeps every earlier constraint |
| Helpfulness | no useful next step | generic help | a specific, useful answer or one good clarifying question |
| Language and style | wrong language or unnatural | right language; stiff, long or off-dialect | natural for the user's language and dialect, short, conversational |

## Judge trust
The judge is trusted only after calibration: a human labels about 30–50 representative replies blind, the judge labels the same replies, and agreement is compared per dimension. About 80 % exact agreement is the first gate; disagreements are kept and read. Until then, judge scores are reported as "not yet trusted".

## Operational metrics
Measured per call on the streaming path: `request_start`, first output, last output → time to first token (TTFT), generation duration, total latency; input, output and cached tokens; output tokens per second. Reported as p50 and p95 (never a mean alone), with output length next to any total. Warm-up calls are marked and excluded. Reliability counts success, timeout, rate limit, provider error and malformed response separately.

Cost is computed from the tokens the provider reports, at the model's list price.

## Running
`evals/promptfooconfig.yaml` runs every golden case through `TurnService` with the configured model and applies the deterministic checks (see the README). Filter with `--filter-metadata` and repeat with `--repeat`. Every turn also lands in the turn ledger with its latency, tokens and cost.
