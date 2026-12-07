# ADR 0012: Voice connections, sessions and concurrency (P8)

- Status: accepted
- Date: 2026-11-14
- Evidence: `tests/test_voice.py` (store once, reconnect, resume, rebuild, cap, text
  exclusion, audio pacing), `tests/test_voice_socket.py` (tickets, origin, cap)

## Context
A voice connection lasts minutes, a text turn seconds. The provider keeps its own session
(context, resume handles valid for two hours, a warning before it closes a connection). The
application session in PostgreSQL is the conversation of record, shared with typed turns.
Three things could go wrong: two writers on one conversation, a lease held for minutes, and
a provider session mistaken for the conversation.

## Decision
- **Two sessions, one truth.** The provider session is a cache of the conversation. Each
  finished spoken turn is stored as two ordinary messages on channel `voice` (its final
  transcripts; an interrupted reply as far as it was heard, marked "…"). Audio is never
  stored. A dropped provider connection resumes with its latest handle; without one (or
  when it is refused) a new provider session is built from the stored conversation.
- **Short leases.** The turn lease is taken for setup (page, summary) and for each stored
  turn, never for the connection. Before a rebuild the coordinator waits until its own
  stored turns are written, then briefly for the lease.
- **One channel at a time.** While a conversation has an open voice connection, typed turns
  on it answer `session_busy`; the mark names its connection, so a browser that reconnects
  (a new connection replaces the old) keeps typing out until the new one ends. The widget
  disables typing while voice is on.
- **Opening.** The browser asks for a ticket with its visitor token (rate-limited like a
  turn); the ticket is random, single use, valid 30 s and bound to tenant, site, visitor and
  conversation, and is sent as the socket's first frame, never in a URL. Sites with listed
  origins have the socket's Origin checked.
- **Limits.** A session ends at the site's cap (10 minutes by default); provider go-away
  triggers a reconnect between turns; a few reconnects in a row without a finished turn end
  the connection. Microphone audio faster than speech beyond a short burst closes it. A
  process serves `voice.max_connections` connections at once, and a visitor holds one of
  them at most: a new connection replaces its earlier one (D-092). A visitor costs one
  bootstrap, so one client address holds at most `voice.max_connections_per_ip` (1 since P12), and `voice.max_connections` is 2
  since P12 ([capacity](../phases/P12.md)).
- **One process.** Tickets and open connections are held in process memory: deployments
  run one worker (as since P5). Several workers would need them in shared state.

## Consequences
- A provider outage loses at most the turn in flight; the conversation continues by text or
  a new voice connection.
- Rolling back to a release before migration 0005 is safe only while no voice message is
  stored (0005's downgrade refuses otherwise); after that, roll forward.
- Voice turns are not counted by the per-turn rate limits individually: a connection is
  admitted like a turn, then bounded by its cap and pacing (see AUTHORITY.md, BACKLOG.md).
