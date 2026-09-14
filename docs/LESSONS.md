# Lessons and Failures

Record things that will save future-you from repeating an error. This is not a changelog.

## Seed lessons from the previous V2 work
- A planning/code snippet can look correct and still use a provider SDK/API incorrectly. Verify fast-moving APIs at execution time with official/current docs and a minimal spike.
- “Same product” does not mean text and voice should own duplicate business logic. Duplication creates behavioral drift.
- Retrieval architecture must be earned by held-out quality/latency/resource evidence; “vector DB = RAG” is not a design rule.
- Local AI components are not free: count RAM, CPU, startup time and the server tier they force.
- Arabic voice quality needs entity/dialect/code-switch evaluation, not WER alone.
- Model output is not authorization for a consequential action.

## Entry template
### YYYY-MM-DD — short title
**What we expected:**
**What happened:**
**Root cause / mental model:**
**What changed:**
**How we test against recurrence:**
