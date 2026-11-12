# ADR 0008: A synchronized catalog: one transaction per change, swapped whole (P7)

- Status: accepted
- Date: 2026-11-10
- Evidence: `tests/test_catalog_sync.py` (PostgreSQL, a scripted store and the hosted
  WooCommerce test store), `tests/test_webhooks.py`

## Context
Search, filters and retrieval need the whole catalog locally: asking the store for every
question is slow and the store's own search is weak. The store keeps changing it: prices,
stock, products published, hidden and deleted, by hand or by plugins. Webhooks say so, but
not reliably: a delivery can be lost, arrive twice, arrive late or out of order, and the
store disables a webhook after five failures in a row. The service runs on a 2 vCPU / 2 GiB
machine next to its database.

## Decision
1. **The store is the authority; the local catalog is a read model.** It answers search and
   filters. Prices and stock in it are snapshots: tools check them with the store before
   they state them as current or act on them (revalidation, P7.3).
2. **Four ways in, one way to write.** A full sync (published products), a poll every five
   minutes (products modified since a cursor, read again with a two-minute overlap), a
   reconciliation every hour (the store's list of published ids and modification times
   against ours: repairs deletions and anything missed) and webhooks. All of them write
   through one call, `CatalogStore.apply`.
3. **One transaction per change, nothing held across a store request.** `apply` locks the
   site's `catalog_state` row, writes the products that changed, marks removed ones
   inactive, moves the cursor, stamps the run and marks the webhook deliveries done, then
   adds one to the version: all of it or none of it. A failed run moves nothing, so the
   next run reads the same changes again. Store requests happen before, outside it.
4. **Writes are idempotent and never go back in time.** A product is written only when its
   content hash changed; a copy older than the stored one (by the store's modification
   time) is ignored. Re-reading is therefore harmless, which is what makes the overlap,
   retries and duplicate deliveries safe.
5. **A webhook is a hint.** Only a body signed with the site's secret is accepted; its
   delivery id is stored once (a unique key per site), and the processor reads the product
   again from the REST API instead of trusting the body. Deliveries are claimed with
   `FOR UPDATE SKIP LOCKED`, retried up to five times, then left to reconciliation. The
   endpoint answers 202 once the delivery is stored.
6. **Served whole.** Each API process holds, per site, a catalog and its retrieval index
   built from one snapshot (read under a share lock on the same state row) and replaces
   both together, without an await in between, when the version moves. A turn reads one
   pair; there is never a catalog of one version with an index of another.
7. **Sync runs outside the API.** `vagent-catalog` (a systemd timer) runs with a pool of two
   connections; the API process only processes webhook deliveries as they arrive. Runs and
   deliveries are logged in the database (`sync_runs`, `webhook_inbox`) and pruned after the
   log retention; a delivery still waiting is never pruned.
8. **Plain tables, row-level security.** Products, variants and categories are rows scoped
   to their site like every other state; one site's catalog can never be read in another's
   scope.

## Alternatives
- *Ask the store at every question*: no full-catalog search, a store round trip per turn,
  and the store's rate limits in the visitor's path.
- *Trust webhook bodies*: a forged or stale body would change prices; reading again costs
  one request per change.
- *Webhooks only*: deliveries are lost and webhooks get disabled; polling and
  reconciliation are cheap at this size (a full sync of the test store: 7 requests, about 2 s).
- *Update the index in place*: the embedding cache is per unit (same text, same vector), so
  a rebuild embeds only the products that changed; a whole new index swapped in is simpler
  to get right than a shared one changed under readers.
- *A queue (Redis, a broker)*: the inbox table is the queue, in the same transaction as the
  catalog it changes.

## Consequences
- A change reaches answers within seconds (webhook) or five minutes (poll); a deletion the
  webhook missed, within an hour. Tools must still revalidate before stating a price.
- Each version change rebuilds the site's index in the API process (memory: two copies
  for a moment). Measured in P7.6; past a few tens of thousands of products this decision
  is revisited (pgvector, incremental index).
- The store's own order of attribute values is kept as it comes.
