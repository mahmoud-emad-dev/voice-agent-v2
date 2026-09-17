# Lessons and Failures

Record things that will save future-you from repeating an error. This is not a changelog.

## Seed lessons from the previous V2 work
- A planning/code snippet can look correct and still use a provider SDK/API incorrectly. Verify fast-moving APIs at execution time with official/current docs and a minimal spike.
- “Same product” does not mean text and voice should own duplicate business logic. Duplication creates behavioral drift.
- Retrieval architecture must be earned by held-out quality/latency/resource evidence; “vector DB = RAG” is not a design rule.
- Local AI components are not free: count RAM, CPU, startup time and the server tier they force.
- Arabic voice quality needs entity/dialect/code-switch evaluation, not WER alone.
- Model output is not authorization for a consequential action.

## P0 foundation

### 2026-09-16 — `extra="forbid"` does not catch a misspelled environment variable
**What we expected:** a typo such as `VAGENT_RUNTIM__ENVIRONMENT` would fail settings validation.
**What happened:** it was silently ignored; only unknown keys in a `.env` file (or constructor arguments) are rejected.
**Root cause / mental model:** pydantic-settings matches the environment against known fields; it never lists unknown `VAGENT_*` variables.
**What changed:** the settings comment states the real guarantee; values that are set are still validated strictly.
**How we test against recurrence:** invalid values are covered by tests; check variable names against `.env.example`.

### 2026-09-16 — The test client needs `httpx2` now
**What we expected:** `fastapi.testclient` works with `httpx`, as in earlier projects.
**What happened:** Starlette 1.6 warns that `httpx` is deprecated for its test client and asks for `httpx2`; it also still uses an `anyio` alias that anyio 4.15 deprecated.
**Root cause / mental model:** test tooling moves with the framework; a warning in the test run is often the first notice.
**What changed:** the dev dependency is `httpx2`; the one `anyio` warning from Starlette's own code is filtered by its exact message in the pytest config.
**How we test against recurrence:** the test run shows warnings (`-ra`); a new one is read, not ignored, and the filter is removed once Starlette updates.

### 2026-09-16 — One resource snapshot on a shared host is noisy
**What we expected:** startup time and idle CPU stable between runs.
**What happened:** on a busy shared host startup ranged from about 0.8 s to 1.3 s and idle CPU from 0 to 2 % over five runs; idle memory stayed the same (55.6 MB).
**Root cause / mental model:** other processes compete for the CPU; memory does not depend on them.
**What changed:** the ledger keeps every run; comparisons use several runs and memory as the stable signal.
**How we test against recurrence:** before reading a startup or CPU change as real, repeat the snapshot and compare the spread.

## Entry template
### YYYY-MM-DD — short title
**What we expected:**
**What happened:**
**Root cause / mental model:**
**What changed:**
**How we test against recurrence:**
