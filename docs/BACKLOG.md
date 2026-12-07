# Backlog

Open items with their trigger; each comes from a measured limit or a review, not a guess.

| Item | Why | Trigger |
|---|---|---|
| Host adapter for the Storefront / block themes | On the test store, offers and the cart work, but the page does not follow searches or highlights | A merchant demo on a WooCommerce theme |
| Re-check products just outside a search's page | Answers re-check only the products returned; one whose live price fell into the budget waits for the next sync (5 min or a webhook) | Stale-miss reports, or price changes faster than webhooks |
| Settle window from the store's own limits | 90 s assumes the store finishes a request within 60 s | A store with longer request limits (set `commerce.effect_settle_s` above them) |
| Per-site bootstrap key | Origin binding binds browsers only | A merchant asks for more than origin binding |
| Dense leg for help pages | Lexical misses some dialect wording ("اغير" vs "تغيير") | Docs dev questions show misses lexical cannot fix |
| Refresh help pages without a restart | Pages are imported at startup | A help site that changes daily |
| Customer accounts for orders | Order lookup uses the shop's guest proof only | Logged-in shoppers |
| pgvector | Not needed at 16–200 products (D-076) | A catalog that no longer fits the process, or several workers |
| `commerce.effect_settle_s` and the 5-minute timer | Starting controls, kept as measured | Staging shows a different store or webhook behaviour |
| Count voice minutes as they pass | Daily voice minutes per visitor and per site are capped (D-085), but counted when a connection closes: a crashed process loses that connection's count | Voice on a public site with real traffic, or a count found missing |
| Voice across several workers | Tickets and open connections are held in process memory (one worker) | A deployment needs more than one worker |
| Voice and typing in one conversation at once | Typing waits while voice is open | A product need for mixed input |
| Barge-in that ignores short backchannels | Still open after P9's measurements: length and level reach 50 % false interruptions at best; word evidence needs a streaming speech-to-text to decide while the visitor speaks (a batch one decides only after) | A streaming speech-to-text measured with word evidence on the voice_v1 clips |
| Voice task success | Failed gate: 12–16 points below text on the same cases (frozen checks, three runs); unfinished Arabic help answers, cart follow-ups (P08.md) | P9 measures both lanes on the same clips; a repeat of each clip to separate variance from misses |
| Spoken order proof | Order keys and emails said aloud are hard to transcribe exactly | Voice order lookups in use |
| Echo reference for barge-in | Residual echo of the agent's own voice, loud enough, is held and transcribed as the visitor's words and takes over | Real-device echo above the level threshold, or word evidence deciding on the agent's words |
| Voice rules that never ask again needlessly | Once in 50 cascade turns the voice prompt asked the visitor to repeat a clear request | A held-out run showing it again |
| Approved speech providers for the cascade | Lane C was measured only on challenger providers for evaluation (batch speech-to-text, no streaming speech); it cannot serve visitors or be the public fallback (ADR 0013) | A streaming speech-to-text and a production text-to-speech with terms for visitors' audio, measured on the same clips |
| Half duplex over WebRTC | Without the browser's echo cancellation the socket mutes the microphone while the agent speaks; the WebRTC path has no such fallback (voice is a beta) | A browser or device without echo cancellation in use |
| An end-of-turn model | LiveKit's local turn detector was read, not run: its licence ties it to LiveKit Agents, and it decides end of turn, not backchannel against takeover (ADR 0013) | Cascade endpointing is the measured limit, and an Agents worker is acceptable |
| Agent in its own process | The API joins LiveKit rooms itself (D-090): no fault isolation, and a release ends every open room | Typed-turn latency under voice load more than 20 % above idle, a crash in the WebRTC library, or more than two rooms at once |
| Rooms waiting for a visitor | An unjoined room holds a voice slot for up to the join timeout (20 s), and the room route checks limits before the page's origin | Slot exhaustion seen, or abuse of the room route |
| A spoken promise with no work behind it | Asked "is there one in black, 256?" with no product on screen, the native model said it would check and then called nothing in 3 of 4 runs; it should ask which product | Voice in real use, or the next change to the voice instructions |
| A refused Gemini key on the OpenAI-style address | It answers 400, not 401, so it counts as a bad request and the fallback model is not tried | Gemini through that address as the text model |
| Gemini 3 text models with tools on the OpenAI-style address | They want their "thought signature" sent back with each tool result; the adapter drops it and the second step is refused | A wish to use one as the text or fallback model |
| A partial answer on the plain turns route | The backup is not tried once part of an answer has arrived, though this route has shown the visitor nothing yet | Timeouts seen on that route |
| The visitor's language in typed replies | An English question on a shop whose main language is Arabic was sometimes answered in Arabic | The next change to the instructions |
| Order questions on a site without orders | Voice says "try again in a little bit"; it should say orders cannot be looked up here | Voice on a site without a shop |
| A fallback model that passes | The mechanism is in; the candidate tried invented prices in 7 of 52 replies without shop tools | Before relying on one provider for paying clients |
| Voice agent memory over LiveKit | About 150 MB a call in the process, released when the room closes; the voice socket adds almost none | More than two calls a process over LiveKit, or a memory alarm |
| A small provider context window for native calls | 34 % cheaper in one run, but it forgot all five facts the visitor had given (five of five kept without it), so it was not built in | A provider window that keeps a summary |
| Two visitors behind one mobile-network address | One voice call per client address: the second is told voice is busy | Voice on a site with many mobile visitors (raise `voice.max_connections_per_ip`) |
| Restarting a long native call from stored text | One trial cost 31 to 44 % less, but 2 of 13 turns got no reply during the reconnect | Native calls longer than five minutes in real use |
| Dumps on another machine | The daily dumps sit beside the database | Before the first client's data |
| A rate limit on confirm and webhook routes | They call no model and repeat nothing, so none was added | Abuse seen in the log |
