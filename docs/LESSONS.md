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

## P1 text turn

### 2026-09-27 — Reasoning models stream thinking before the answer
**What we expected:** the first streamed chunk is the start of the reply.
**What happened:** reasoning models send `delta.reasoning` chunks first; counting them would report a fast first token while the visitor still sees nothing.
**Root cause / mental model:** the stream carries more than the visible answer.
**What changed:** time to first token counts the first visible content only; reasoning effort is a model setting.
**How we test against recurrence:** the adapter test streams a reasoning chunk before content and checks the reply and timing.

### 2026-09-27 — Provider APIs move under a plan
**What we expected:** to add a native Gemini text adapter next to the OpenAI-compatible one.
**What happened:** the current docs ignore `temperature` on newer models and lead with a newer request style; nothing could be checked live in the phase.
**Root cause / mental model:** a provider adapter written from docs alone repeats the earlier "snippet looked right" failure.
**What changed:** the adapter waits until a Gemini text model is actually chosen (D-018).
**How we test against recurrence:** a new adapter lands only with a live smoke call and recorded response shapes in its tests.

### 2026-09-27 — An unanchored ignore pattern hid a folder
**What we expected:** a new `benchmarks/models/` folder to show up in `git status`.
**What happened:** the P0 `.gitignore` line `models/` (meant for local model weights) ignores every folder with that name.
**Root cause / mental model:** a `.gitignore` pattern without a leading slash matches at any depth.
**What changed:** ignore patterns for top-level folders are written with a leading slash.
**How we test against recurrence:** after adding a folder, check `git status` shows it before committing.

## P2 context and sessions

### 2026-10-03 — An empty store is falsy
**What we expected:** `store or InMemorySessionStore(...)` to create a store only when none was passed.
**What happened:** a test passed its own store and the service quietly used a different one: the in-memory store defined `__len__`, so an empty store counted as false.
**Root cause / mental model:** `x or default` tests truthiness, not presence; any container-like object is false while empty.
**What changed:** the store has no `__len__`, and optional dependencies are checked with `is None`.
**How we test against recurrence:** session tests pass their own store and assert on what it holds; a store swapped behind the test's back fails them.

### 2026-10-06 — An English summary can mistranslate an Arabic word
**What we expected:** a summary in English keeps the visitor's preferences intact.
**What happened:** in 2 of 3 runs the summary of an Egyptian chat rendered «أرز» (cedar, a scent) as "rice". Budgets, categories and dislikes survived (18 of 18 checks).
**Root cause / mental model:** a word with two meanings is translated without the context that disambiguates it; an English summary is cheaper than an Arabic one, but translation is a lossy step.
**What changed:** `summary_v2` keeps names of scents, materials, ingredients and features in the chat's own language and script; 0 of 3 runs mistranslated it, with the same summary size.
**How we test against recurrence:** the summary probe folds the long golden v1 conversations three times per model and checks that every folded critical fact is still in the summary.

### 2026-10-06 — A site profile line can override the visitor's language
**What we expected:** "Primary language: Arabic" in the site profile to describe the shop, with the behaviour contract's "reply in the visitor's language" deciding the reply.
**What happened:** the baseline answered the English greeting "hi there" in Arabic 5 of 5 times, a case it passed in P1. Longer English messages were answered in English.
**Root cause / mental model:** a short message carries little language signal, and a site-level "primary language" reads like a default. Facts about the audience are instructions to a model unless the prompt says what they do not decide.
**What changed:** `site_v2` says who the visitors usually are and that the reply language follows each visitor's latest message; 5 of 5 and 3 of 3 in English on the two text models.
**How we test against recurrence:** golden v0 g10 and the golden v1 language cases run on every prompt change.

### 2026-10-07 — A voice model is a poor summarizer
**What we expected:** the summary to cost about as much as a short turn on any model.
**What happened:** on the realtime models a summary took 16–20 s (p50, up to 27 s) and about $0.011, sixty times a text model's cost; the turn that folded waited for it.
**Root cause / mental model:** a Live model only answers in audio; the summary is spoken, transcribed and billed as audio output.
**What changed:** with a live-lane turn model, a text model writes the summary (D-035).
**How we test against recurrence:** every summary attempt records its time, tokens and cost on the turn record; the comparison reads them per model.

### 2026-10-07 — Provider limits include a daily token cap
**What we expected:** request and per-minute token limits to be the ones that bind evaluation runs.
**What happened:** after a day of golden runs and probes, the baseline model's daily token limit was reached mid-run; half the turns of that run failed as rate limited and the run was discarded.
**Root cause / mental model:** a 52-case multi-turn run sends about 60 000 tokens with summaries; a few full runs plus probes fill a daily cap.
**What changed:** runs are planned against the daily token budget, and probes use the smallest set of cases that answers the question.
**How we test against recurrence:** run summaries count call errors separately from failed checks, so a rate-limited run is visible and not read as a quality drop.

## Entry template
### YYYY-MM-DD — short title
**What we expected:**
**What happened:**
**Root cause / mental model:**
**What changed:**
**How we test against recurrence:**
