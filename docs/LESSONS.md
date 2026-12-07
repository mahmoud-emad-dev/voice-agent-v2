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

## P3 tools and page effects

### 2026-10-13 — A checker can fail a correct answer
**What we expected:** a tool case to fail only when the model or the tool was wrong.
**What happened:** in the first tool run two of the misses were correct replies: one wrote a price as "5,199" and the check looked for "5199"; one answered through a different, equally valid tool.
**Root cause / mental model:** a case encodes one way to be right; models find others.
**What changed:** the checker normalises thousands separators, and cases list `optional` tools that may also be used; both before the cases were frozen.
**How we test against recurrence:** every miss of a new case set is read before the set is frozen; checker changes after the freeze are not allowed.

### 2026-10-13 — A smaller page description cost more per turn
**What we expected:** fewer page tokens to make turns cheaper.
**What happened:** the shortest formats (ids only, or JSON) saved 30–40 page tokens but the model then called tools to learn what it could have read, so input per turn rose by 60–80 % and 3 of 11 page cases failed.
**Root cause / mental model:** page facts the model must otherwise fetch are cheaper on the page than in a tool round trip.
**What changed:** page context keeps one line per visible product with catalog facts (`lines_v1`).
**How we test against recurrence:** page cases record page tokens, input per turn and unnecessary calls together; a format is judged on all three.

### 2026-10-14 — A product name at the end of a sentence was not found
**What we expected:** a reply naming a product to highlight it.
**What happened:** "… and Samsung Galaxy Z Flip3 5G." highlighted only the first product; on the demo store a name without its bracketed note ("… Lightning Connector" for "… Connector (MFi)") was missed too.
**Root cause / mental model:** the catalog normaliser keeps dots for model numbers, so a sentence-final dot stuck to the name; replies shorten names.
**What changed:** sentence-final dots are ignored, and names also match without a trailing note in brackets or the brand, in English and Arabic.
**How we test against recurrence:** browser flows on the test host, plus unit cases for each spelling found on the demo store.

### 2026-10-14 — Mixed-direction text needs its own direction
**What we expected:** the widget's direction (from the page) to suit every message.
**What happened:** on an Arabic page an English message showed its question mark and full stop on the wrong side; giving the input automatic direction then put the Arabic placeholder's ellipsis on the wrong side.
**Root cause / mental model:** the bidi algorithm places neutral punctuation by the element's base direction; a message's base direction must come from its own text, while an empty field has none.
**What changed:** messages and cards use automatic direction; the input does only while it has text.
**How we test against recurrence:** the browser flows check the direction attribute; the lab-store screenshots are reviewed for each widget change.

### 2026-10-15 — A gate in a pipeline did not stop the commit
**What we expected:** a failing lint step to stop the commit command that followed it.
**What happened:** twice a lint finding reached a commit: the gate's output went through `tail`, whose exit status replaced the gate's, and inside the gate `a && b` lines do not stop `set -e` when `a` fails.
**Root cause / mental model:** shells report the last command of a pipeline or list.
**What changed:** the gate runs one command per line under `set -eo pipefail`, and is called with `pipefail`; the findings were fixed in the next commit, never by rewriting history.
**How we test against recurrence:** the gate prints its last step only when every step passed.

## P6 durable state

### 2026-11-07 — A lease shorter than the slowest turn
**What we expected:** a 60 s turn lease to be "longer than any turn".
**What happened:** review counted the worst case: a summary fold, three tool rounds and the answer, each up to the 20 s model timeout, is 100 s; after 60 s a second turn could claim the session and both would append.
**Root cause / mental model:** a lease bounds a crash, but a live holder can outlive it; time alone cannot protect the writes.
**What changed:** writes carry the lease token (fencing), and settings refuse a lease that does not outlast `model.timeout_s × (tools.max_rounds + 2)`.
**How we test against recurrence:** a store test where a turn that lost its lease cannot append or fold; a settings test for the bound.

### 2026-11-07 — Row-level security also applies to housekeeping
**What we expected:** the daily prune to delete expired rows with one statement per table.
**What happened:** review noted that the prune runs as the service role, so row-level security applies: an unscoped DELETE sees no rows and silently deletes nothing.
**Root cause / mental model:** policies hold for every statement of a role that is subject to them, not only for request handling.
**What changed:** the prune goes site by site over the registered sites, each in a scoped transaction.
**How we test against recurrence:** a test prunes expired state of two tenants as the service role and checks what is left as the owner.

### 2026-11-07 — Proof of "the visitor said it" must cover the value
**What we expected:** a quote found in the visitor's message to make a preference explicit.
**What happened:** review showed a quote like "I like" passed for any value, so the model could store its own choice as stated.
**Root cause / mental model:** evidence must bind the claim, not only exist.
**What changed:** explicit also needs the value inside the quote (a budget by its digits).
**How we test against recurrence:** cases where a real quote does not contain the value stay inferred (not stored by default).

### 2026-11-08 — A sandboxed unit cannot create its own writable folder
**What we expected:** the backup unit's `ExecStartPre` to create its dump folder.
**What happened:** on a fresh server the unit failed with 226/NAMESPACE: `ReadWritePaths=` is set up before any command runs, and the folder did not exist yet.
**Root cause / mental model:** systemd builds the sandbox first; the paths it names must already exist.
**What changed:** the release script creates the folder (0700, postgres) before enabling the timer.
**How we test against recurrence:** the release-script test checks the folder and its owner.

### 2026-11-08 — A validation error is a log line
**What we expected:** a settings error at startup to name the setting and stop the service.
**What happened:** on staging a cross-group rule failed (a lease shorter than the slowest turn with a 60 s model timeout); the error printed the whole settings input, and the service log received part of a model key.
**Root cause / mental model:** validation errors include the input by default, and a failing start writes them to the journal; settings are where every secret is.
**What changed:** every settings model hides its input in errors; the deployment example states the lease bound next to the model timeout.
**How we test against recurrence:** a settings test makes a cross-group rule and a secret field fail with keys set and checks that no value appears.

## P7 a real shop and a help site

### 2026-11-10 — A hidden product never came back
**What we expected:** a product the shop unpublished and later published again to reappear at the next sync.
**What happened:** review reproduced it staying hidden: deactivation kept the product's content hash, so the republished copy looked unchanged and the hash gate skipped it.
**Root cause / mental model:** a hash gate compares content; "not sold" is state too, and it must be part of what the gate sees.
**What changed:** deactivation clears the stored hash, so the next copy is always written.
**How we test against recurrence:** a sync test that hides a product by reconcile and publishes it again.

### 2026-11-10 — Webhook delivery ids are per webhook per second
**What we expected:** a delivery id to name one delivery, so it alone could dedupe.
**What happened:** WooCommerce builds it from the webhook id and the current second (and makes a new one per retry): two products saved in the same second share it, and the second was dropped.
**Root cause / mental model:** an id that looks unique was never designed to be; read how it is made before keying on it.
**What changed:** the inbox is unique per (delivery id, resource id); every delivery refetches the product from REST anyway.
**How we test against recurrence:** a test with two products under one delivery id in the same second.

### 2026-11-10 — The store re-issues the cart token every second
**What we expected:** a cart token to stay the same for one cart, so comparing tokens tells carts apart.
**What happened:** the hosted contract test failed: the add answered with a different token for the same cart (a signed token whose issue time changes each second). An earlier probe had passed only because both requests fell in one second.
**Root cause / mental model:** a bearer token is a credential, not an identity; the identity is inside it.
**What changed:** carts are compared by the session id in the token's claims; the fake store re-issues tokens on every answer.
**How we test against recurrence:** the commerce contract checks the cart id across handles on the fixture, the fake store and the hosted store.

### 2026-11-10 — One HTTP client kept one shopper's cookies for the next
**What we expected:** the store client to be stateless between requests.
**What happened:** debugging the token change showed the shared client holding `woocommerce_cart_hash` and `items_in_cart` cookies from an earlier shopper's cart.
**Root cause / mental model:** HTTP clients keep cookies by default; a client shared by every visitor of a site must not.
**What changed:** the store client uses a cookie jar that accepts nothing.
**How we test against recurrence:** the hosted contract test reads two carts through one client.

### 2026-11-10 — The store keeps running a request we gave up on
**What we expected:** after a timeout and a read-back showing nothing, a second click could safely send again.
**What happened:** review pointed out that PHP keeps running a request whose client disconnected (30 s of CPU, behind a 60 s server timeout): a quick second click could add the line twice.
**Root cause / mental model:** a timeout is our limit, not the server's; "not seen yet" is not "not happening".
**What changed:** an unanswered send is only read from the cart for 90 s after the send time; the send time is never moved by an outcome.
**How we test against recurrence:** a fake store that applies a request late, after a quick second click; a 200-offer stress run with late applies.

### 2026-11-11 — Question words decided which help section won
**What we expected:** BM25 over help sections to find nothing for an unrelated question.
**What happened:** "what is the capital of France" scored higher than "how long is the warranty", on "what", "is" and "the".
**Root cause / mental model:** prose units share function words with every question; catalog texts are short and were tuned with them.
**What changed:** a stop-word option in the normalization profile, on for the docs profile only, with an abstain floor.
**How we test against recurrence:** no-answer questions in `tests/test_docs.py` and `docs_v1`.

### 2026-11-12 — A library logs what our code never would
**What we expected:** request logs without secrets, because our own `woo.request` line names only the path template.
**What happened:** on staging the HTTP library's own logger wrote `HTTP Request: GET <full URL>` at INFO: the REST OAuth query (consumer key and signature) and an order lookup's key and billing email reached the journal.
**Root cause / mental model:** a dependency's logger inherits the root level; our tests never ran the real logging setup at INFO with a shop request.
**What changed:** `configure_logging` keeps the HTTP library's loggers at WARNING; the test store's read key was rotated.
**How we test against recurrence:** `tests/test_logging.py` runs the real logging setup at INFO and DEBUG with an order lookup and searches the output for the key and email.

### 2026-11-12 — A token the server gives is not a cart the browser holds
**What we expected:** the cart token read by the widget to name the shopper's own cart, as it did in every development check.
**What happened:** a first-time guest had no WooCommerce session cookie; the token named a new session the browser never held. The add and our read-back both succeeded, the shop's cart page stayed empty, and the widget said "added".
**Root cause / mental model:** every check had a browser that already had a cart; a server-side read-back proves the line is in the cart the token names, not in the one the shopper sees.
**What changed:** the storefront starts the guest session on page load (merchant-side snippet, ADR 0009 amendment); the widget reads the browser's own cart before saying "added".
**How we test against recurrence:** a browser test where the storefront's cart lacks the line (the widget must not say "added"); deployment checks with a fresh browser.

### 2026-11-14 — A spoken turn started without the page the visitor was on
**What we expected:** a voice conversation sees the same page context as a typed one.
**What happened:** the first clip run asked "how much is this one?" on a product page; the agent searched instead of answering, because the voice entry point loaded the session but never resolved the page the widget sent.
**Root cause / mental model:** the voice path called the session and tool steps of the text path but not the page step; unit tests built their context by hand, so nothing noticed.
**What changed:** the voice start runs the text path's own page resolution under the same short lease.
**How we test against recurrence:** a test that the page sent with the ticket reaches the voice context; the clip runner plays page-dependent clips.

### 2026-11-14 — Voice turn records lacked the products found and shown
**What we expected:** a voice turn's record lists the same product ids as a typed one, so the same checks score it.
**What happened:** the constraint checks failed on voice turns that were right: the record had tool names but no ids.
**Root cause / mental model:** the voice coordinator wrote its own small record instead of reusing the text path's event record.
**What changed:** both channels use one public `event_record`/`command_ids`.
**How we test against recurrence:** the voice tool test asserts the ids.

### 2026-11-14 — A provider waits for audio, not for silence you never send
**What we expected:** sending one clip and stopping would end the visitor's turn.
**What happened:** the provider's activity detection never saw the end of speech; the next turn got no reaction.
**Root cause / mental model:** a real microphone sends silence continuously; end of speech is detected from it.
**What changed:** the clip runner and smoke play a continuous microphone (100 ms frames, silence between turns).
**How we test against recurrence:** every voice eval uses the continuous microphone.

### 2026-11-14 — Short backchannels interrupt the native provider
**What we expected:** "آه", "تمام" or "uh-huh" while the agent talks would be ignored with the right sensitivity.
**What happened:** they interrupted 17–18 of 21 trials under every documented setting; real barge-ins also worked.
**Root cause / mental model:** the provider starts a new turn on any speech over its own; turn-taking beyond that is not configurable on the native lane.
**What changed:** reported as a failed gate (D-081); P9 measures an application-owned barge-in and the cascade's endpointing on the same clips.
**How we test against recurrence:** `evals/voice/run.py` turn-taking clips, with per-setting runs.

### 2026-11-18 — a Live model writes text at speaking pace
**What we expected:** the cascade's reply would be written in a second or two, as text models write.
**What happened:** the Live model used as the text model streamed its text at about 12.5 characters a second after a first token of about 1.8 s; a spoken-length reply took 10–14 s to be whole, and some ran past the 20 s request bound while already being spoken.
**Root cause / mental model:** a Live model produces speech and its transcript together, so its text arrives as fast as it would be said.
**What changed:** the cascade speaks the reply as it is written (first clause, then sentences: D-087); the Live adapter's bound is on silence (no new text) within a hard total, not on the whole reply.
**How we test against recurrence:** `evals/voice/cascade.py --turn` records first text, first chunk and whole reply per case; adapter tests for a slow reply and a silent model.

### 2026-11-19 — automatic language detection fails on one-word speech
**What we expected:** a speech-to-text left to detect the language would get "زين زين" or "إيه" right, as it does whole sentences.
**What happened:** one-word utterances came back in other languages ("Sehen, sehen", "и", "Ja!"), so a backchannel read as a takeover.
**Root cause / mental model:** detection needs more speech than a backchannel gives; on full requests automatic detection was the better choice (code-switching).
**What changed:** the side speech-to-text that judges speech over the agent is pinned to the site's language (D-088).
**How we test against recurrence:** the voice_v1 dev turn-taking clips with word evidence, per language setting.

### 2026-11-27 — A guarded write whose result nobody reads guards nothing
**What we expected:** every write after a click's claim names the claim, so a click that lost it could not do harm.
**What happened:** reviewing the return workflow, the write before the send was guarded but its result was ignored: a click whose claim lapsed while the shop was slow changed no row, and still sent.
**Root cause / mental model:** the guard protects the row, not the effect. The effect must depend on the guarded write having succeeded, and the claim must be fresh when the send starts.
**What changed:** one write records the effect as pending and renews the claim; only the caller whose write matched a row sends.
**How we test against recurrence:** a second click takes over and finishes while the first waits on a slow shop; the shop must be asked once.

### 2026-11-28 — Recovery code nobody calls
**What we expected:** a return left pending by a crash is finished by `recover`, which every scenario tested.
**What happened:** the tests called it; the service never did. A pending return would have waited for the visitor to click again.
**Root cause / mental model:** scenarios prove the method, not that something runs it.
**What changed:** the service runs recovery at startup and at every settle period, and an outage or one bad row does not end the loop.
**How we test against recurrence:** a test leaves an effect pending and lets only the background loop finish it, after two failing passes.

### 2026-12-01 — A tool's yes was read as the whole answer
**What we expected:** a returns specialist with the policy loaded and the shop's check would be more careful than the general role.
**What happened:** a visitor who had opened sealed earphones was told they could be returned. The shop's check had said yes.
**Root cause / mental model:** the check sees the order, the dates and the quantity. Our prompt said its answer outranks the policy, so a true but partial fact beat the rule that applied.
**What changed:** the check's result says what it does not cover, its no is final and its yes is not; a condition the visitor mentions makes a yes uncertain.
**How we test against recurrence:** a test where the first model says yes to an opened product and the task must escalate.

### 2026-12-01 — The agent said it had stopped what was already sent
**What we expected:** a click needs no words: the card shows the outcome.
**What happened:** after a confirmed return, "cancel everything" got "I've stopped it". Nothing had been stopped, and nothing could be.
**Root cause / mental model:** the voice model hears the conversation, not the page. An effect outside its context did not happen, as far as it knows.
**What changed:** when a card is answered the model is told the stored outcome, read from the database and not from the browser.
**How we test against recurrence:** a test that the outcome is told once, only for the visitor's own card, and an evaluation case that cancels after a click.

### 2026-12-03 — The backend model stopped using its tools
**What we expected:** the instructions for delegated work only shape the answer, so a model that uses tools in a typed chat uses them here too.
**What happened:** asked for "something to block noise on long flights", the backend called no tool and the visitor was told we could not help. Precise requests worked, and the evaluation set is mostly precise requests.
**Root cause / mental model:** with reasoning off, this model decides between answering and calling a tool from the wording alone. Text about how the answer will be spoken tipped it towards answering. Each rewrite fixed one request and broke another.
**What changed:** delegated work runs with low reasoning, which is configuration. The instructions stayed.
**How we test against recurrence:** before a model serves delegated work, repeat a few open-ended requests and count the tool calls; one pass of a precise request shows nothing.

### 2026-12-03 — A comparison without its settings
**What we expected:** 41 of 48 against 31 in one run each shows how much better delegating is.
**What happened:** repeats gave 35 to 38 against 31 to 33. First we called the 41 luck. Then we found it had run with the backend's reasoning unset, which we had noted as off and which the provider treats as on.
**Root cause / mental model:** two things were missing: a second run, to see how far a result moves by itself, and the settings as the provider applies them. An empty setting is also a setting.
**What changed:** the documents give three runs per mode with the setting named, and say where the lead comes from.
**How we test against recurrence:** a comparison names every setting that reaches the model, unset ones included, and has at least two runs of each side.

### 2026-12-05 — The rollback that needed what had just broken
**What we expected:** a release that cannot start is put back by itself, so a bad release costs seconds.
**What happened:** in a drill a wrong setting stopped the new release, and then the old one too: both read the same settings file. The service stayed down until someone repaired it.
**Root cause / mental model:** a rollback only undoes what the release changed. Settings, secrets, the schema and the providers are shared by both releases.
**What changed:** a release is checked against the settings and the schema while the old one still serves. Nothing shared is found broken after the switch.
**How we test against recurrence:** the release script's tests refuse a release at its check and prove that the running one was not touched.

### 2026-12-05 — A limit that let in more than it could serve
**What we expected:** four calls, because an earlier ramp with an easy load had shown six without gaps.
**What happened:** with sustained calls six were accepted and some were cut off with a message meant for abuse: the process was late, so audio arrived in bunches and looked too fast.
**Root cause / mental model:** an overloaded service looks like a misbehaving visitor. Refusing the next call is kind; failing all of them is not.
**What changed:** the limit is what the real model is expected to allow, and the one over it is told at once.
**How we test against recurrence:** capacity is a ramp with steady traffic until something fails, and the limit is set below that step.

## Entry template
### YYYY-MM-DD — short title
**What we expected:**
**What happened:**
**Root cause / mental model:**
**What changed:**
**How we test against recurrence:**
