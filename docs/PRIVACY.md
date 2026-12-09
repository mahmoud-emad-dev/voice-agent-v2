# Privacy, retention and deletion

What the service keeps about a visitor, where, for how long, and how it is deleted. The
visitor is anonymous: there are no accounts and no payment details. Delivery details (name,
phone, e-mail, address) are given only to order: they go to the shop's cart and are held in
memory for an hour, never written to a record. When a visitor tells them to the assistant, the
turn in which it enters them is kept as "gave the delivery details", without them; a detail said
in another turn stays in that conversation until it expires.
What can still be personal is what a visitor types, so the rule is to keep little, for a
stated time, and to be able to delete it.

## What is kept

| state | where | owner | lifetime (default) | removed by |
|---|---|---|---|---|
| visitor (random id, created and last-seen times) | `visitors` | tenant → site | until unseen for longer than a visitor token lasts (`identity.token_days`, 30): it can no longer come back as that visitor | `vagent-prune` (daily); delete-my-data |
| visitor token | the browser's `localStorage` for the site | the visitor | `identity.token_days`, renewed at each page load | delete-my-data clears it; expiry |
| conversation (session row: summary, page state, demo cart, offers, and, when kept, what the visit is about: subject, limits, recommended product ids) | `sessions` | visitor | idle expiry (`sessions.idle_ttl_s`, 30 min), moved by each turn | `vagent-prune`; delete-my-data; with its visitor |
| messages not yet folded into the summary | `messages` | session | with their session | with their session |
| preferences (key, short value, kind, confidence, source session) | `preferences` | visitor | stated: `memory.retention_days` (30) after last stated; inferred: `memory.inferred_days` (7), and only if `memory.store_inferred` | `vagent-prune`; `forget_preference`; delete-my-data; with its visitor |
| voice time (seconds per UTC day, no content) | `voice_usage` | site (linked to its visitor while the visitor exists) | `observability.retention_days` (30); the daily limits read only today's rows | `vagent-prune`; delete-my-data and visitor expiry remove the link to the visitor, not the seconds, which keep counting for the site's daily limit |
| return request (item, quantity, reason, order number, shop receipt; the order key and billing email only while it is open) | `workflows` | visitor | open: 15 minutes to confirm; once it ends, the order key and email are removed and the rest is kept `observability.retention_days` (30). One the shop has not answered for yet is kept until it has | the write that ends it; `vagent-prune` (also closes unanswered ones); delete-my-data; with its visitor |
| turn records (ids, timings, tool names and validated arguments, token counts) | turn ledger file | deployment | `observability.retention_days` (30) | `vagent-prune` |
| visitor text in traces (message, reply, tool arguments) | tracing backend | deployment | only with `observability.trace_visitor_content`, for the stated retention; the widget tells the visitor before the first message | the backend's own retention |
| database dumps | `/var/backups/vagent-db` on the server | operator | 7 daily dumps; the dumps before the last 5 releases, at most 14 days | rotation by `vagent-db-backup` |

Not kept: audio, account data, the quote a preference was checked against, request bodies
or headers in logs.

Who reads what the visitor types: the configured model provider and, when a deployment names a
fallback model, that provider too, with the same context, for the turns the first one failed.

Who hears the visitor's voice: the speech providers of the site's voice lane, while a voice
connection is open, and nothing is kept on our side. Native lane: the realtime model's
provider. Cascade lane: the configured speech-to-text and text-to-speech providers, plus the
text model as for typed turns. With word evidence on the native lane, the configured
speech-to-text provider also hears the speech held while the agent talks (only that). The Groq speech adapters are used for evaluation with test
clips only and are not configured for visitors' audio. Over WebRTC, the audio also passes
through the deployment's own LiveKit server, which relays it and keeps nothing. The live
caption (the visitor's words shown while they speak) is the browser's own speech
recognition: the widget uses it on the device when the browser has it installed there, and
otherwise the browser sends that audio to its maker's speech service (Chrome: Google) under
the browser's terms; the widget receives only the words, shows them, and never sends or
keeps them.

## Delete my data

`DELETE /api/v1/widget/visitor` with the visitor's token (the widget's "Delete my data",
confirmed by a second click) deletes the visitor row; the foreign keys delete what it owns
in the same statement: its sessions, their messages, its preferences, its return
requests (a return the shop already recorded stays with the shop). Its voice time stays as
seconds per day without the visitor's id, so the site's daily limit still counts it. The browser forgets
the token and the conversation; the next page load starts a new visitor. A second delete
answers the same (nothing left to delete).

What it does not rewrite:
- turn records: they hold ids, timings and tool arguments, not the visitor's text (unless
  visitor-text tracing is on), and they age out after `observability.retention_days`;
- traces with visitor text (only when that setting is on): they age out with the
  backend's retention, which the visitor was told;
- database dumps: a deleted visitor is gone from the daily dumps at most 7 days after the
  deletion, and from every dump at most 14 days after it (the pre-release dumps, kept for
  rollback only, are removed after 14 days).

## Logs, records and traces

- Application logs carry request ids, paths without query strings, status codes, timings,
  error kinds and session ids, never request bodies, headers or tokens (tests check that keys,
  the database password, the token secret and a visitor token never reach the logs or the
  turn ledger).
- Turn records carry ids, not raw text, unless visitor-text tracing is on. Tool arguments
  are kept (short filter values such as a category or a price limit); the memory tools'
  quote, which is the visitor's verbatim words, is never recorded; nor are the order key and
  billing email that lookup_order checks an order with. What a visitor types (an order
  number, key or email) stays in their own message in the session, as any message does,
  and is deleted with it. A shop cart token is never stored: the session keeps a digest of
  which cart only.
- Metric and span attributes are ids, names and numbers; visitor text appears in spans only
  with visitor-text tracing on.
- Database errors name rows by ids only.

## Who can read and write what

- `vagent_migrate` owns the schema and runs migrations (`alembic upgrade head`) before a
  release; nothing runs as it at runtime.
- `vagent`, the service and `vagent-prune`, reads and writes rows only (no DDL), and
  row-level security limits it to the tenant and site each transaction declares; with no
  declared scope it sees nothing. The prune goes site by site for that reason.
- Both log in over the local Unix socket with peer authentication: there is no database
  password to keep.
- The visitor token secret (`VAGENT_IDENTITY__TOKEN_SECRET`) lives in the service's
  settings file only. Changing it invalidates every token: every visitor becomes a new
  one at their next page load, and their earlier conversations and preferences are no
  longer reachable (they are pruned as unseen visitors).
