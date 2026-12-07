# ADR 0013: Voice lanes, default and fallback, and voice over WebRTC (P9)

- Status: accepted
- Date: 2026-11-20
- Evidence: `tests/test_cascade.py` (cascade lane over fake speech, takeover, tools),
  `tests/test_voice.py` (app-owned barge-in, hold and cut), `tests/test_livekit.py` (room
  route, admission, token scope), `tests/test_livekit_room.py` (agent in the room, same
  session), `evals/voice/run.py` (turn-taking and answer clips, `voice_v1` dev and held-out),
  `evals/voice/browser.py` (first sound and interruption in Chrome, socket and WebRTC),
  `evals/voice/cascade.py` (cascade lane, stage timings)

## Context
P9 puts three voice lanes on the one business core (TurnService, ToolRunner, authority,
sessions, page effects; ADR 0011):
- **A, native**: Gemini Live hears, decides when the visitor finished, answers and calls
  tools. Its own turn detection decides interruptions (the P8 settings, frozen).
- **B, native with app-owned barge-in**: the same native session, but the application
  decides a takeover. Visitor speech over the agent pauses the agent; a run of speech long
  and loud enough (700 ms, -40 dBFS) takes over, anything shorter resumes it.
- **C, cascade**: speech-to-text, then the same TurnService path as a typed turn (with short
  voice rules), then text-to-speech. The reply is spoken as written, sentence by sentence.

Two transports carry any lane: the voice WebSocket from P8 (raw audio frames), and WebRTC
through a self-hosted LiveKit server.

All numbers below are from synthetic clips (generated voices), mostly one run with small n.
Lane C was measured only on **challenger providers (Groq Whisper batch + Orpheus, no
streaming TTS), evaluation only**: never real visitors. Those numbers are neither lane C's
ceiling nor its floor; streaming STT and a production TTS were not measured.

## Decision
- **The turn-taking gate is not met.** The gate is < 5 % false interruptions (a backchannel
  such as "تمام" stopping the agent) on held-out clips. On `voice_v1` held-out (6 clips x 3):
  lane A interrupted on 15/18, lane B on 6/18; barge-in (a real takeover) A 9/9, B 6/9.
- **A over B, by a rule fixed before the held-out run.** B is preferred only if its score
  is at least 3 trials better than A, its silence p95 is under 300 ms and barge-in is 100 %.
  B passed the first two and failed barge-in: it missed "لا لا، مش دي، التانية" in 3/3
  trials. The miss is structural: short words separated by pauses longer than the gate's
  200 ms gap restart the speech run, so it never reaches 700 ms. B was not re-tuned on
  held-out clips.
- **Public defaults to text.** Voice is an opt-in Beta per site (D-089): offered only on the
  sites a deployment names in `VAGENT_VOICE__SITES`, with a visible "Beta" label on the
  microphone; the server refuses voice tickets elsewhere, not only the widget.
- **Lanes where voice is enabled.** Default: lane A. Fallback: lane B (length rule) or A,
  by site profile. Lane C stays a debuggable, evaluation-only lane until approved
  production speech providers (a streaming STT such as Deepgram and a production TTS) are
  measured; then it may become the fallback.
- **Re-decide** when a lane meets the turn-taking gate on held-out clips.

## WebRTC: self-hosted LiveKit, the API is the agent
The room route admits the visitor exactly as the voice ticket does, makes an opaque room,
gives the browser a short-lived token for that room only, and the API process joins the
room itself as the agent and runs the same voice session (D-090).
- Why: no job dispatch and no room or participant metadata to trust or forge (tenant, site
  and session stay in the task hosting the room); no second database pool; one release.
  Only the LiveKit client library is added, not an agent framework.
- Costs: no fault isolation (the WebRTC library shares the process that serves typed
  turns); a release ends every open room, and the widget starts a new one on the same
  conversation; deployments sharing one LiveKit server and key can mint each other's rooms
  (room prefixes separate them, the key does not): use one key per deployment when that
  matters.
- The agent keeps up to a second of reply audio queued in LiveKit: WebRTC sends from that
  queue on its own thread, so it covers the event loop when typed turns, tools or the
  database keep it busy. With 100 ms queued, replies broke up (Chrome, three replies: 34
  gaps, 2.8 s of silence; with a second: 6 gaps, 0.4 s). A hold or a cut clears the queue at
  once. Each room's closing log line counts the gaps inside replies by cause (the loop late,
  the provider late), and the widget reports the audio WebRTC concealed per turn.
- The native lane plays Gemini Live's speech at half amplitude (-6 dB). The provider sends it
  normalized to about -0.7 dBFS peak and -14 dBFS RMS; after WebRTC's Opus it reached 0 dBFS
  with clipped samples at the visitor (3 and 7 in two replies), and it sounded loud on a
  phone. At -6 dB: peaks about -5.6 dBFS, RMS about -20 dBFS, no clipped samples.
- Capacity, measured on one process with a fake provider answering at twice real time (8 s
  replies): 1 / 2 / 4 / 6 / 8 concurrent calls, all ready, 0 gaps; process CPU 45 / 55 / 88 /
  98 / 112 %; typed p95 on the fake text model 158 ms idle, 288 / 250 / 425 / 645 / 502 ms
  under load. Default `max_connections` 4 (a call takes one slot, room and session
  together); 6 is the edge.
  P12 measured it again with sustained calls and the real model: the default is now 2
  ([capacity](../phases/P12.md)).
- Split the agent into its own process when any of these holds: typed-turn latency under
  voice load more than 20 % above idle with the real text model, any crash in the WebRTC
  library, or more than four concurrent calls needed.
- LiveKit Cloud was considered as a written comparison only (price, quotas, resources); no
  account was made and nothing was measured on it. The owner chose self-hosting.

Measured over WebRTC (synthetic clips):
- Browser, lane A, speech end -> first sound p50/p95: socket 1873 / 2650 ms (n 9), WebRTC
  2088 / 2755 ms (n 6; only 6 of 16 trials returned the metric, not yet explained). Same
  clips in pairs: about +190 ms p50 for WebRTC.
- Interruption signal -> silence in the browser: socket 45 / 76 ms, WebRTC 41 / 46 ms (n 4).
- Lane B: false interruptions 12/21 valid trials, barge-in 6/6 (`voice_v0.1`, one run). Clip
  start -> hold at the visitor 249 / 445 ms (n 6), against 31 / 65 ms on the socket. The
  test harness ran visitor and server in one process, so part of that gap may be harness.
- Lane C over WebRTC: not measured (the free provider's daily limit stopped it after 4
  trials, no result).

## Turn detector
LiveKit's local v1-mini end-of-turn model was evaluated on its documentation and licence,
not run. Its licence allows use only inside the LiveKit Agents framework, which this design
does not use. It also predicts end of turn, not backchannel versus takeover, so it does not
address the failed gate. A separate Agents worker is the path if it is wanted later.

## Scorecard
Synthetic clips; "= A" means assumed, not measured. Socket unless marked.

| | A | B | C (challenger) |
|---|---|---|---|
| task success, 25 clips | 19-20/25 (text 23/25) | = A | 17/24 strict, 18/24 spoken form (one run) |
| entity accuracy | 0.88-0.92 (4 runs) | = A | 0.84 |
| false interruptions, held-out | 15/18 | 6/18 | not measured |
| barge-in, held-out | 9/9 | 6/9 | not measured |
| agent silent after clip start, held-out p50/p95 | 235 / 1698 ms | 47 / 93 ms | not measured |
| speech end -> first audio, server p50/p95 | 1413-1522 / 2106-2374 ms | = A | 8358 / 13705 ms (n 25) |
| speech end -> first audio, browser p50/p95 | 1873 / 2650 ms (n 9) | = A | estimate: server + ~370 ms |
| tool reliability | blocking tools, 0 forbidden effects | same bridge | same ToolRunner; no sentence while a tool runs |
| auditability | provider transcript | + gate and hold records | full turn record and stage timings |
| cost (estimate, list prices) | ~$0.075 per minute of talking | = A, + side STT if words | ~$0.058 per minute of agent speech |
| resources, one session | ~3-4 CPU-s/min, ~80 MiB | socket = A; WebRTC +22-30 % of a core, +~20 MiB | ~105 MiB peak |
| provider dependence | one | one (+ STT for words) | three (STT, text, TTS), each behind a port |

Costs are on different bases (A per minute of talking, C per minute of the agent's speech)
and are not directly comparable. All runs used free tiers; nothing was spent.

## Consequences
- Business rules, authority and page effects stay single across all lanes and both
  transports; only turn-taking and transport differ.
- Voice is a Beta on named sites; a site owner sees the label and can stay on text.
- Lane C is the most debuggable lane (every turn is an ordinary text turn with timings),
  and the slowest measured: a Live model writes at speaking pace, so on challenger providers
  speech end -> first audio was p50 ~8.4 s. A faster non-Live text model for the cascade is
  a later owner decision.

## Limits
- W1 (the agent answering over the tail of a question) is covered by unit tests only.
- Echo of the agent's own voice in held speech can take over; an echo reference is needed.
  Real-device echo cancellation was not measured.
- Word evidence for B on a batch STT was worse than the length rule (best 15/24 against
  12/24 on dev clips) and is not claimed; word evidence on a streaming STT is not measured.
- WebRTC has no half-duplex fallback when the browser lacks echo cancellation (a Beta limit).
- The live caption needs `SpeechRecognition.start(track)`: desktop Chrome has it; Chrome on
  Android and Safari do not, so there the visitor sees the level and a placeholder, and the
  words about a second after they stop.
- The browser must reach the LiveKit server: a public `wss://` URL for signalling and its
  media ports (UDP, with TCP as fallback). A first room that never gets ready makes the
  widget use the voice socket instead; after that the conversation stays on the socket for
  the page.
- The human-voice gate is open: no owner recordings in Arabic have been measured.
