# ADR 0007: WooCommerce as the commerce authority, reached through one small port (P7)

- Status: accepted
- Date: 2026-11-09
- Evidence: checks against a hosted WooCommerce 11.3.1 test store (WordPress 7.2), the
  Store API and REST API documentation, `tests/test_commerce.py` (the contract on the fixture
  adapter, the WooCommerce adapter against a fake store, and the hosted store)

## Context
Until P7 the shop was a fixture: its catalog was the authority and the cart a JSON value in
the session. A real merchant runs WooCommerce, which owns prices, stock, carts and orders,
and changes them without telling us. P7 has to sell against that truth while the core stays
a website agent, not a WooCommerce agent.

WooCommerce offers two HTTP APIs. They do different jobs:

| Need | REST API v3 (`/wc/v3`) | Store API (`/wc/store/v1`) |
|---|---|---|
| Who it is for | servers with a merchant key (read-only key is enough to read) | shoppers; unauthenticated |
| Catalog incl. unpublished, stock quantities, `date_modified_gmt` | yes; `modified_after` + `dates_are_gmt` for polling | published products only, no stock quantity |
| The price a shopper pays, purchasability, max quantity | raw meta | yes (`prices` in minor units, `is_purchasable`, `add_to_cart.maximum`) |
| A shopper's cart | no | yes; the `Cart-Token` header names it (no cookie or nonce) |
| A guest's order | any order (an admin key reads all orders) | only with its proof: order key + billing email |
| Auth over plain HTTP | one-legged OAuth 1.0a (signature over the home host with the request's scheme) | none needed |

Facts checked on the hosted store (not taken from snippets): REST keys do not authenticate
the Store API; a variation is added by its own id alone; refusals come as codes
(`woocommerce_rest_product_out_of_stock`, `…_partially_out_of_stock`,
`…_missing_attributes`, `…_cart_invalid_product`); an unknown Cart-Token gives a new empty
cart; the order endpoint answers 401 for a wrong key or email and 404 for an unknown number,
and its body holds the billing and shipping addresses.

## Decision
1. **Two APIs, each for its own job.** The catalog sync reads the REST API with a read-only
   key held on the server. Everything a shopper is told or does goes through the Store API:
   live offers (answer time and action time), the cart effect and its read-back, and the
   order read. No merchant credential is ever sent to a browser or used on a shopper's behalf.
2. **Cart continuity: the shopper's own Store API cart, named by its Cart-Token.** When the
   widget runs on the storefront, it reads the Cart-Token of the shopper's own Woo session
   (a same-origin `GET /cart`, cookies included) and hands it to the agent with the confirm
   click; the agent adds the confirmed line with that token, and the storefront's cart,
   mini-cart and checkout show it (checked: a storefront cart, then a server add with its
   token, then the browser's cart holds both lines). Without a storefront session (the agent
   on another origin, tests) the agent opens a cart of its own and keeps its token in the
   session.
3. **`CommercePort` is small**: `live_offers`, `read_cart`, `add_to_cart`, `order`. Items
   are addressed by the backend's own ids (`ItemRef`: product, and variation when there is
   one). Two adapters: WooCommerce, and a fixture adapter over the fixture catalog for tests
   and offline evaluation. A shared contract test holds them to the same meaning.
4. **Failure semantics are part of the contract.** Reads retry within a bound (timeouts,
   connection failures, 5xx, short 429s). The effect is sent once: a refusal is a
   `CommerceError` with a kind; no answer after sending (timeout, dropped connection, 5xx) is
   `EffectOutcomeUnknown`, which the caller resolves by reading the cart, never by resending.
   A connection that was never made is a plain failure.
5. **Order lookup uses WooCommerce's own guest proof** (number + order key + billing email)
   through the Store API. Wrong number, key or email all read as "not found", and the view
   keeps no address, payment or contact data.

## Alternatives considered
- **Store API with the browser's cookie session only** (the widget calls Woo itself): the
  effect would happen in the browser, out of the application's revalidation, idempotency and
  reconciliation. Kept only as the way the widget obtains the shopper's Cart-Token.
- **A companion WordPress plugin on the merchant site** (a same-origin bridge endpoint): one
  more thing to install, version and secure on every merchant site, for nothing the Store API
  and its Cart-Token do not already give.
- **The REST API for live facts and carts**: it has no shopper cart, and it would put an
  admin-scoped key on the hot path of every answer.

## Consequences
- The agent can only sell what the Store API sells, at the price it quotes; a store that
  hides a product from the Store API hides it from the agent too.
- Carts the agent opens itself (no storefront session) are not the browser's cart; on the
  storefront they are. Handing an agent-opened cart to a browser on another origin is left
  open (no checkout link is built).
- A Cart-Token is a bearer credential for one cart: it is stored only in the session row and
  never logged or traced.
- WooCommerce is the only platform. Another one would be a third adapter of the same port.
