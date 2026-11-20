# Privacy, retention and deletion

What the service keeps about a visitor, where, for how long, and how it is deleted. The
visitor is anonymous: there are no accounts, names, e-mail addresses or payment details.
What can still be personal is what a visitor types, so the rule is to keep little, for a
stated time, and to be able to delete it.

## What is kept

| state | where | owner | lifetime (default) | removed by |
|---|---|---|---|---|
| visitor (random id, created and last-seen times) | `visitors` | tenant → site | until unseen for longer than a visitor token lasts (`identity.token_days`, 30): it can no longer come back as that visitor | `vagent-prune` (daily); delete-my-data |
| visitor token | the browser's `localStorage` for the site | the visitor | `identity.token_days`, renewed at each page load | delete-my-data clears it; expiry |
| conversation (session row: summary, page state, demo cart, offers) | `sessions` | visitor | idle expiry (`sessions.idle_ttl_s`, 30 min), moved by each turn | `vagent-prune`; delete-my-data; with its visitor |
| messages not yet folded into the summary | `messages` | session | with their session | with their session |
| preferences (key, short value, kind, confidence, source session) | `preferences` | visitor | stated: `memory.retention_days` (30) after last stated; inferred: `memory.inferred_days` (7), and only if `memory.store_inferred` | `vagent-prune`; `forget_preference`; delete-my-data; with its visitor |
| voice time (seconds per UTC day, no content) | `voice_usage` | visitor | with its visitor (the daily limits read only today's rows) | delete-my-data; with its visitor |
| turn records (ids, timings, tool names and validated arguments, token counts) | turn ledger file | deployment | `observability.retention_days` (30) | `vagent-prune` |
| visitor text in traces (message, reply, tool arguments) | tracing backend | deployment | only with `observability.trace_visitor_content`, for the stated retention; the widget tells the visitor before the first message | the backend's own retention |
| database dumps | `/var/backups/vagent-db` on the server | operator | 7 daily dumps; the dumps before the last 5 releases, at most 14 days | rotation by `vagent-db-backup` |

Not kept: audio, account data, the quote a preference was checked against, request bodies
or headers in logs.

Who hears the visitor's voice: the speech providers of the site's voice lane, while a voice
connection is open, and nothing is kept on our side. Native lane: the realtime model's
provider. Cascade lane: the configured speech-to-text and text-to-speech providers, plus the
text model as for typed turns. With word evidence on the native lane, the configured
speech-to-text provider also hears the speech held while the agent talks (only that). The Groq speech adapters are used for evaluation with test
clips only and are not configured for visitors' audio. Over WebRTC, the audio also passes
through the deployment's own LiveKit server, which relays it and keeps nothing.

## Delete my data

`DELETE /api/v1/widget/visitor` with the visitor's token (the widget's "Delete my data",
confirmed by a second click) deletes the visitor row; the foreign keys delete what it owns
in the same statement: its sessions, their messages, its preferences, its voice time. The browser forgets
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
