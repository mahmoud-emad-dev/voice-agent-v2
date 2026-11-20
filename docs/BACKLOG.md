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
