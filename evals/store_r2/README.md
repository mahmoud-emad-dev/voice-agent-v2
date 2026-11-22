# store_r2

A frozen 30-task Arabic (Saudi) / English suite for the text agent on a live WooCommerce
electronics shop: prices, brands, categories, ranges, stock, comparisons, needs, accessories,
products the shop does not sell, policies, navigation, multi-turn refinement, variants, cart
offers and the "ok" that must not add anything, and replies to other languages.

Tasks hold no product names, prices or SKUs. Each one's `oracle` is resolved against the
shop's catalog (Store API, public) when the run starts, so the suite re-runs unchanged after
the catalog changes; a task whose oracle finds nothing is recorded as skipped.

    uv run python -m evals.store_r2.run --label base --store <shop url> \
        --agent <agent api url> --site <site id> --out-dir <dir>

Writes `store_r2-<label>.json` (every turn and check) and `.md` (summary and table): strict
task success, tool accuracy, retrieval success, live-fact correctness, UI-action success,
forbidden effects (cart changed, foreign script, a claimed add), per-language and per-kind
results, latency. Each task uses a fresh visitor session and a fresh storefront cart, which
must still be empty at the end.
