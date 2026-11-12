# ADR 0009: The shop owns the cart; the widget names it with the storefront's cart token (P7)

- Status: accepted
- Date: 2026-11-10
- Evidence: checks on a hosted WooCommerce 11.3.1 store (a cart started in the browser and
  then added to by the server with the token the browser read; an unknown token on a
  write), `tests/test_shop_cart.py`, `tests/test_commerce.py`, `tests/test_origin.py`;
  amended 2026-11-12 after the staging deployment (first-time shoppers, see Amendment)

## Context
Until P7 the cart was a value in our session, and the page's own cart only mirrored it. A
real merchant's cart is WooCommerce's: checkout, coupons, shipping and payment read it, and
the shopper changes it on the storefront too. An offer the visitor confirms in the widget
must land in that cart, once, and the agent must read that cart when asked about it.

## Options
| | Store API with the storefront's Cart-Token (chosen) | Woo customer session cookie, sent by us | A companion WordPress plugin (same-origin bridge) | Our own cart, mirrored into Woo by the page |
|---|---|---|---|---|
| Same browser continuity | yes: the token names the browser's own session cart | yes, but needs the cookie, which pages cannot read (HttpOnly) | yes | only if every mirror succeeds |
| Widget on another origin | the widget runs on the storefront page, so it reads the token same-origin; our API is cross-origin (CORS for the storefront only) | no: cookies are not ours to send | yes | yes |
| Security | the token is a bearer credential for that one cart: sent per call, never logged or stored (a 16-character digest identifies which cart for reconciliation) | handling shopper cookies server-side | plugin code in the merchant's WordPress, its updates and permissions | two carts that disagree |
| Logged-in shoppers | the token follows WooCommerce's session, guest or customer | same | same | no |
| Headless | yes (Store API is the headless API) | no | no | partly |
| Simplicity | no install on the store; one GET for the token | brittle | a plugin to build, ship and support | the P6 model, wrong authority |
| Reconnect, several tabs | every tab of the browser shares the session cart; a token the shop forgot gives `cart_expired`, the widget reads it again once | same | same | per tab |

Checked on the store: a cart started by the browser (cookie session), its token read with a
same-origin `GET /wp-json/wc/store/v1/cart`, a server add-item with that token: the browser's
cart page shows both lines. A write with an unknown or tampered token is refused (401,
`woocommerce_rest_missing_nonce`) and names a new empty cart. The token is a signed token around the
cart's session, re-issued with a new issue time on later answers: two tokens name the same
cart when the session inside is the same, so carts are compared by that id, never by token.
Our client to the store keeps no cookies: it serves every shopper of the site.

## Decision
1. The shop's cart is the cart. On a commerce site the confirmed line is added with the
   Store API to the cart the storefront gave this browser; the session keeps only a copy
   (what the widget shows when the shop cannot be read) and the offer's effect state.
2. The widget learns at bootstrap that the site has a shop, reads the storefront's cart token
   same-origin, and sends it with turns (so `get_cart` reads the real cart) and with confirm
   clicks. It never calls the page's own add-to-cart then: that would add the line twice.
3. Authority stays as in P3/P6: only the visitor's click confirms, an offer is revalidated
   against the shop's live terms first, and model text never adds anything.
4. At most one effect per offer: the offer is claimed under the session lock before the
   single add request; concurrent clicks get `in_progress`, repeats `already_added`.
5. No answer to the add (timeout, dropped connection, 5xx): `outcome_unknown`, never a
   retry. The cart is read back and compared with the item's quantity read just before the
   add: grown by the line means applied. Otherwise the offer stays `unknown` and the visitor
   is told so. The store keeps running a request our client gave up on (PHP-FPM's
   execution limit counts CPU time, behind the web server's 60 s read timeout), so for a
   settle window after the send (`commerce.effect_settle_s`, 90 s) a click only reads the
   cart; after it, a cart still at the earlier quantity means the add never landed and the
   click may send it. A claim left by a crash waits the same window.
6. A refusal (out of stock, quantity over stock, not purchasable) releases the offer:
   nothing was added. An unknown token is `cart_expired`: never "not added", never a new cart.
7. A merchant site lists its storefront origins; the widget bootstrap for that site is
   accepted only from a page of one of them (the browser's Origin header). That revisits
   D-065: a visitor token for a merchant can only start on the merchant's pages. CORS lets
   those pages read our answers; it is not the boundary.

## Consequences
- Checkout, coupons and payment stay in WooCommerce's own flow; the agent never places or
  pays for an order.
- A widget embedded on a page that is not the storefront (another origin) has no cart token:
  its confirms answer `cart_expired`. Such an embedding would need the companion plugin.
- The copy of the cart in the session can lag the shop; the agent reads the shop when the
  visitor asks about their cart and says so when it cannot.

## Amendment (2026-11-12): the storefront must hold a session before the widget reads its token
The evidence above covered shoppers who already had a WooCommerce cookie session. On the
staging deployment a first-time guest had none: WooCommerce starts the guest's session
cookie only when something is put in the cart, so the widget's same-origin read of the cart
returned a token naming a fresh session that the browser never holds. The add landed in that
cart, the read-back confirmed it, and the shop's own cart page stayed empty while the widget
said "added".

Decision 2 therefore has a merchant-side requirement: **the storefront starts the guest's
WooCommerce session on front-end page loads** (the storefront session snippet: a few lines
in the same small file that embeds the widget, see [HOST-CONTRACT](../HOST-CONTRACT.md)).
This is not the companion plugin rejected above: it adds no endpoint, no permissions and no
bridge, only starts the session WooCommerce would start at the first add anyway. Rechecked
on staging with a fresh browser (session cookie on the first load, double click, one line in
the shop's cart page) and with a returning shopper.

The widget also stops trusting the server's read-back alone: after an `added` it reads the
storefront's cart in the browser (same origin) and says "added" only when the line is there;
otherwise it says the shop added it to another cart and asks the visitor to reload, and
reports the mismatch with the turn's acks.
