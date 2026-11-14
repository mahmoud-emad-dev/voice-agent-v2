# ADR 0011: Native voice is a channel of the same agent (P8)

- Status: accepted
- Date: 2026-11-14
- Evidence: `tests/test_voice.py` (coordinator over a fake provider, protocol parsing),
  `tests/test_voice_parity.py` (same answers and page commands as text),
  `tests/test_browser_e2e.py` (voice in Chrome), `evals/voice/` (voice_v0 on the real
  provider; results in `docs/phases/P08.md`)

## Context
P8 adds speech. A speech-to-speech model (the "native" lane) hears the visitor, decides
when they finished, answers in its own voice and calls tools. The agent's truth (catalog,
cart, help pages, sessions, authority, page effects) already exists and is tested for text.
The risk is a second agent growing beside the first: its own catalog code, its own cart
rules, its own UI path.

## Options
1. **A voice agent**: a VoiceTurnService with its own tools and prompts. Fast, and every
   business rule then exists twice.
2. **Force voice through `TurnService.handle`**: one turn function for both. A realtime
   session is not a request/response turn: the provider streams, interrupts, calls tools
   mid-speech and holds its own short context; wrapping it in `handle` would fight that.
3. **A voice coordinator over the shared core** (chosen): voice gets its own session
   coordinator, and everything that is business truth is called, not copied.

## Decision
- `RealtimeVoicePort` (application) says what the application needs from a provider: open a
  connection with a setup (system text, history, tool declarations, voice profile, optional
  resume handle), stream microphone audio, answer tool calls, read typed events (audio,
  transcripts, tool calls and cancellations, interruption, turn end, usage by modality,
  resume handles, go-away). The Gemini Live adapter (`adapters/outbound/voice`) speaks the
  provider's WebSocket protocol; the key is sent as a header and never leaves the server.
  The port has one real implementation and a test fake; a second provider (the P9 cascade
  is a different lane, not a second port) would be the moment to revisit its shape.
- `VoiceSession` (application) runs one browser connection. Its context comes from
  `TurnService.voice_start`: the same sections, budgets and fencing as a typed turn plus a
  short voice prompt (`voice_v1`). Tool calls run through `TurnService.voice_tools`: the
  same `ToolRunner`, `requires`, validation, live re-pricing and authority; their events go
  through the same `InteractionDispatcher` to the same `UICommand`s, and the widget runs them
  with the same code as text.
- Spoken agreement is not authorization: voice may propose a cart line; only the card's
  click adds it (unchanged from P7, see AUTHORITY.md). No tool that adds, confirms or pays
  is offered to any model.
- A provider's tool-call cancellation drops the result it no longer wants; it undoes
  nothing (an effect committed by the application stays committed, as in text).
- Provider and model: Gemini Live, `gemini-4-live` by default (per site in `VoiceProfile`),
  thinking at its minimal level so tools stay blocking. The phase was planned on 3.8 Live;
  4 Live replaced it officially at the same price, and a side-by-side smoke showed equal
  reliability and latency with better Egyptian transcription (P08.md). Provider voice
  activity detection is used as is (its settings in `VoiceProfile`); P9 owns explicit
  endpointing.
- Spoken wait: a blocking tool leaves the model silent. The browser shows "checking" and
  plays a quiet cue after `WAIT_CUE_MS` without a result; it never speaks words of its own.
  The model may say a brief "one moment" first (voice prompt); facts only after the result.
  Each voice turn records the silence the visitor heard (`tool_silence_ms`).

## Consequences
- Business rules, authority and page effects have one implementation for both channels;
  parity is a test, not a promise.
- Voice depends on one provider's realtime protocol; the adapter is the only place that
  knows it.
- Transcripts come from the provider and can be wrong; stored turns hold what it heard,
  and entity accuracy is measured (voice_v0).
- The provider's turn detection lets short backchannels ("تمام", "آه") interrupt the agent
  and none of its settings changes that: the false-interruption gate failed (D-081). The
  native lane's best answer to it, an application-owned barge-in, is measured in P9 beside
  the cascade on the same clips.
