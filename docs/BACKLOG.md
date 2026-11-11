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
| Prune sync history and handled webhooks | `sync_runs` and `webhook_inbox` keep every row (about 12 MB a year of runs per site at the 5-minute timer) | Before a second commerce site, or when the 0004 tables pass a few MB |
