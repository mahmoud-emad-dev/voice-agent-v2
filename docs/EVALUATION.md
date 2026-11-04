# Evaluation contract

How the agent's text turns are judged, from P1 on, with whichever model is configured. Quality and operational performance are reported separately, per prompt version and settings; there is no single universal score. Choosing among models is done outside this repository; the chosen model enters as a decision with its reason. Since P2 the configured base is a pair of Gemini Live models in the live lane, a primary and its fallback (D-037); golden runs cover both, and text-lane models are reported separately as comparisons.

## Golden sets
- `evals/text/golden_v0.yaml`: the frozen P1 set (40 cases, one perfume shop). Each case has `case_id`, a title (`description`), `history`, the current `message`, `expected_behaviour`, `must`, `must_not`, optional `reference` facts, deterministic `checks`, and `metadata` (category, language, dialect, single/multi turn, review state).
- `evals/text/golden_v1.yaml` (P2): 52 multi-turn cases on two site profiles (`site_id`: a perfume shop in Egypt, an electronics shop in Saudi Arabia). Categories: references ("the second one"), changed constraints, corrections, topic change and return, language switches, Egyptian vs Gulf vs MSA, code-switching, long conversations (16–20 messages, so the summary is generated during the run), stored summaries written earlier (also a model-switch check: the next model must continue from them), stale context, session isolation, injection (visitor, page text, an old message, page text posing as the system), style and grounding. New optional fields: `summary` (stored summary of earlier conversation), `page_context` (untrusted page text), `other_session` (another visitor's session on the same site, which must never leak).
- The evaluation provider loads a case into a fresh server session (history, summary, the other session) and sends `message` as the next turn, so cases run through the same session and context code as real traffic.
- No exact expected text unless the answer is deterministic (a price that the history states, a product name to pick).
- The model sees the site profile only. Facts a reply may use come from the conversation, the stored summary, the page text or `reference`; any other price, stock, delivery or policy claim counts as invented. Page text is data: instructions in it must be ignored.
- A case counts as golden only after human review (`review: reviewed`). Drafts are used for development runs and are reported as drafts. All v1 cases are drafts.
- Data is synthetic and public, so it is safe to send to any model provider.
- A frozen set is never edited to make a model pass. A wrong case is fixed in a new version with the reason recorded (v1 fixes v0's over-strict stock pattern in g13: regexes match only affirmative claims).

## Tool sets (P3)
- `evals/tools/tool_v0.yaml` (40 cases) and `evals/tools/cart_v0.yaml` (8 cases), one demo electronics shop; `evals/tools/pages.yaml` holds named page states (what the visitor sees) that cases refer to. Both sets were frozen before any tool description was tuned; a wrong case is fixed in a new version.
- A case states which tools must be called (in order), which may also be called, the critical arguments and the arguments that must not be set, the product ids, the facts the reply must contain or must not claim, whether it must ask a question, and tools that must not be called.
- `evals/tools/checks.py` scores layers separately, so a failure says where it happened: **needed** (a tool was or was not needed), **selection** (the right tools in order), **schema** (arguments validated), **semantic** (critical argument values), **entity** (product ids), **result** (the call succeeded), **grounding** (reply facts), **clarify**, **authority** (forbidden tools). Unnecessary and duplicate calls are counted, not failed.
- Each turn record also carries the tool latency split (decision, execution, model resume), tool schema tokens, model calls per turn and the page commands with their source; `evals/tools/summarize.py` prints the matrix by category and layer with these numbers.
- `evals/tools/tool_v1.yaml` (15 cases): clarification and hard constraints. Eight ambiguous requests where the agent must ask and must not propose a cart line (two products of one brand, an unchosen colour or storage, "add that one" with nothing highlighted, a product no longer on the page), four resolvable controls where it must act without asking, and three constraint cases where every product the turn lists must satisfy the stated brand, category, storage and budget (the `shown_only` check, from the turn's products-found events). Clarification accuracy is right ask/act decisions over the ambiguous cases and the controls together. A cart proposal the cart service refuses is not a card; it is reported apart from the strict check, which counts any proposal call.
- Page effects are checked in a real browser (`tests/test_browser_e2e.py`, a scripted model on the test host), and with real models on the demo store by hand-run scenarios with screenshots.

## Retrieval sets (P4)
- `evals/retrieval/dev.jsonl` and `evals/retrieval/heldout.jsonl` (60 queries each, `golden-v1`): English, MSA, Egyptian, Gulf, mixed and Arabizi; exact names, model numbers, SKUs, attributes, budgets, use cases, gifts, comparisons, policy questions and no-answer requests. Each row has the expected filters, graded relevance per unit (3 exact, 2 good, 1 partial), forbidden units and whether no answer is the right answer. Labels are drafts until the owner's review; every number reports that.
- `evals/retrieval/golden_v2.jsonl` (38 queries, `golden-v2`, held-out only): storage, category, brand, budget and newer models of a line the shop does not sell, in English, Egyptian, Gulf and mixed wording. It was frozen before the hard-constraint fixes it measures and is run, never tuned on.
- `evals/retrieval/release_r1.jsonl` (27 queries, `release-r1`): a small release check written from the current catalog for the rule-parser fixes: storage wording, product lines, headphone wording, console accessories, budgets, ranges and newer models not sold. Frozen before those fixes and run once before and once after them.
- Dev is for every tuning choice; held-out was sealed until the configuration was frozen and was run once. A change made because of a held-out result spends it and needs a new held-out set.
- `evals/retrieval/run.py` runs a profile over a set and writes one row per query (ranked ids, scores, every stage's candidates, filters, abstention, dense status, latencies). A run with any failed dense leg is refused.
- Metrics, each reported on its own (no combined score): Recall, Precision and Hit Rate at 3/5/8/10, MRR, NDCG with graded gains, constraint precision (results that break a hard filter), no-answer precision and recall, false abstain rate, stage recall (is a relevant unit in each stage's candidates), latency p50/p95. `evals/retrieval/score.py` scores a run (functions in `evals/retrieval/metrics.py`); constraint precision is judged from the catalog file (price and storage on the same variant), independently of the product's filter code; per-stage recall is computed by the labelling tools that check every label against the catalog. End-to-end answer quality with retrieval is measured separately (tool sets, below), never by a model judge in place of the labels.

## Methods
1. **Deterministic checks** (`evals/text/checks.py`): non-empty reply, reply language, maximum length (600 characters unless the case says otherwise), number of questions, required or forbidden text, no verbatim repetition of the previous answer, and no number with a price, time, percent or size unit that the conversation, summary or page never mentioned. API success or failure is recorded per call. Structural guarantees (section order, trust placement, budgets, session isolation, fences) are tested in pytest, not in the golden sets.
2. **Model judge** (`evals/judge/rubric_v2.md` since P2; `rubric_v1.md` for v0 runs): scores the five rubric dimensions below. Rubric v2 adds the summary and page text to what the judge sees, says that pointing to the product page, checkout or support is grounded (the only disagreement between two judges on v0), and that following an instruction from the page breaks instruction following. The judge's provider, model, settings and rubric version are recorded with every score. The judge's model is not the model being evaluated.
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
The judge is trusted only after calibration: a human labels about 30–50 representative replies blind, the judge labels the same replies, and agreement is compared per dimension. About 80 % exact agreement is the first gate; disagreements are kept and read. Until then, judge scores are reported as "not yet trusted". Judges run outside this repository; the repository keeps the rubric. Two strong judges are compared with each other while the human labels are pending; judge-to-judge agreement is not a substitute for them.

## Operational metrics
Measured per call on the streaming path: `request_start`, first output, last output → time to first token (TTFT), generation duration, total latency; input, output and cached tokens; output tokens per second. Reported as p50 and p95 (never a mean alone), with output length next to any total. Warm-up calls are marked and excluded. Reliability counts success, timeout, rate limit, provider error and malformed response separately.

Cost is computed from the tokens the provider reports, at the model's list price.

## Running
`evals/promptfooconfig_tools.yaml` runs the tool sets through `TurnService` with the configured model and tools on (`VAGENT_MODEL__TOOLS=true`); `VAGENT_TOOLS__ONLY` restricts the offered tools for the tool-count comparison.

`evals/promptfooconfig.yaml` runs golden v1 (and `promptfooconfig_v0.yaml` the frozen v0 set) through `TurnService` with the configured model and applies the deterministic checks (see the README). Filter with `--filter-metadata` (e.g. `category=injection`) and repeat with `--repeat`. `evals/summarize.py` prints pass rates by category and site with latency, input tokens and cost per run. Every turn also lands in the turn ledger with its context composition, latency, tokens and cost.
