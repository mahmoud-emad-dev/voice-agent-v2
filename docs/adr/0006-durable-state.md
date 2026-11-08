# ADR 0006: Durable, tenant-owned application state on PostgreSQL (P6)

- Status: accepted
- Date: 2026-11-08
- Evidence: [phases/P06.md](../phases/P06.md) (schema, measurements), [PRIVACY.md](../PRIVACY.md),
  tests `test_session_store.py`, `test_isolation.py`, `test_memory.py`, `test_privacy.py`

## Context
Release 1 held conversations in process memory, took the site from the request body and
remembered nothing across visits. A restart lost every conversation; any browser could name
any site; a session id was the only credential. Release 2 needs state that survives restarts,
belongs to a tenant, a site and a visitor, can be remembered selectively and can be deleted.

## Decision
1. **PostgreSQL 18 is the state store**, used through SQLAlchemy Core (async, psycopg 3), schema
   by Alembic (expand-only, no grants; the owner role migrates before a release). The store
   ports stay; the in-memory stores keep the same contracts for development and fast tests.
2. **Ownership is in the schema**: tenant → site → visitor → session → message, visitor →
   preference; every row carries its tenant and site, composite foreign keys keep them equal
   to the parent's, and cascades run only toward what a parent owns.
3. **The server decides the scope**: a signed visitor token from the widget bootstrap; every
   store call carries the scope and matches it; another scope's state answers like missing
   state.
4. **Row-level security underneath**, set per transaction, so a query that forgets its scope
   still sees nothing of another tenant. Registry tables (tenants, sites) stay outside it.
5. **Short transactions, no model call inside one**; one turn per session by a lease in the
   session row, with fenced writes.
6. **Memory is structured and policed**: a few preferences with provenance, explicit only on
   verified evidence, inferences off by default, a capped context section.
7. **Every durable thing has an end**: retention by a daily prune, visitor deletion by
   cascade, rotating backups.

## Alternatives considered
- **Keep memory, add Redis**: durable enough for sessions, but a second service for one
  process, no relational ownership, and still a database needed for preferences and later
  vectors.
- **An ORM with a unit of work**: hides the statements that make concurrency correct (atomic
  position reservation, conditional lease, row lock on confirm) behind sessions and flushes.
- **Isolation by queries only**: correct today, but one missed predicate leaks a tenant;
  row-level security costs one statement per transaction.
- **A generic memory bucket written by the model**: easy, but unverifiable and unbounded.

## Consequences
- Conversations survive restarts and deploys; a database outage is a short 503, not lost
  state.
- A turn pays five short transactions (tens of milliseconds on the development host); idle
  memory rises ~35 MB for the database libraries.
- Deployments need PostgreSQL, two roles, a token secret, the migration step and the backup
  units; the release order is migrate, then switch.
- Visitors are anonymous; accounts, per-site origin binding and off-host backups remain open.
