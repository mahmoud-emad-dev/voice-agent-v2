# Host contract: embedding the agent widget

The widget is one module script. A site loads it and implements a small page API; the
widget never edits the site's DOM. It reads what the visitor sees, asks the page to show
things through that API, and draws its own highlight around elements the page locates.

```html
<script type="module" src="https://AGENT/widget/widget.js"
        data-api="https://AGENT" data-site="SITE_ID"></script>
```

The agent's origin must list the site's origin in `VAGENT_HTTP__CORS_ORIGINS`, because
module scripts and the API calls are cross-origin.

`widget.js` is a small loader with one address for every release. It reads the release's
asset version from `GET /api/v1/widget/config` and imports the widget from
`/widget/v/<version>/`, whose files are cached for good; a release changes the version, so
the next page load runs the new widget whatever a CDN keeps (D-082).

### On a WooCommerce storefront
The storefront embeds two things, both in one small file of the store (no plugin, no
secrets): the widget's script tag, and the **storefront session snippet**, which starts the
guest's WooCommerce session on front-end page loads when there is none yet:

```php
add_action('wp_loaded', function () {
    if (is_admin() || wp_doing_ajax() || wp_doing_cron()) { return; }
    if (!function_exists('WC') || WC()->is_rest_api_request() || !WC()->session) { return; }
    if (!WC()->session->has_session()) { WC()->session->set_customer_session_cookie(true); }
});
```

Without it a first-time shopper's cart token names a cart the browser does not hold, and a
confirmed line lands where the shopper never sees it ([ADR 0009](adr/0009-shop-cart.md),
amendment). The widget checks the browser's own cart before it says "added".

On load the widget reads `GET /api/v1/widget/config`. When the deployment keeps visitor
text (`visitor_text_days` set), it shows a one-line notice with the period before the
first message.

## `window.AgentHost` (version 1)

| member | what the widget expects |
|---|---|
| `version` | `1` |
| `getPage()` | `Promise<PageState>`: what the visitor sees now (shape below) |
| `onChange(callback)` | call `callback(PageState)` after every page change (navigation, filters, cart) |
| `showSearch(search)` | show a search: `{query?, category?, brand?, color?, min_price?, max_price?, in_stock?, use?, sort?}`; resolve `{ok, product_ids?}` with the ids now listed, or `{ok: false, error}` |
| `locate(productId, {reveal})` | `Promise<Element \| null>`: the element that represents the product (its card, or the product area on its own page). With `reveal`, render it first if it is further down the current listing. Never scroll; the widget does |
| `openProduct(productId)` | open the product's page; `{ok}` |
| `openCart()` | show the cart; `{ok}` |
| `addToCart(productId, {quantity, options})` | optional: add the line to the page's own cart after the visitor confirmed it in the widget; `{ok}` or `{ok: false, error}` |
| `mount(element)` | optional: place the widget's element in a slot of your own |
| `openPage(path)` | optional (sites with pages to send the visitor to, such as a help site): open this page of the site |
| `locateSection(anchor)` | optional: the element of this section of the current page, or `null` |
| `texts` | optional: `{en: {title, ready, placeholder}, ar: {...}}`, the assistant's name and prompts on this site (plain text, at most 80 characters each) |

A site without products (a help site) answers `showSearch`, `locate`, `openProduct` and
`openCart` with "not here" (`{ok: false}` or `null`); the agent never sends it product
commands, since its tools are the help pages' own. Its page state is `view: "other"` with
the page path as `route` (`web/docs-site/docs-host.js`).

`PageState` is the server's page contract (`src/vagent/domain/page.py`): `view`
(`home`, `listing`, `search`, `product`, `compare`, `cart`, `policy`, `faq`, `other`),
`route`, `lang`, `category`, `query`, `filters`, `sort`, `total`, `visible` (screen order,
`{position, id}`), `product` (`{id, selected}`), `cart_count`. Product ids are the shop's
SKUs, the same ones the catalog and the tools use. The page state is untrusted
description: the server enriches visible ids with catalog facts and never treats names or
prices from the browser as true.

Sites built on the Nabd demo store expose `window.NabdPage` instead; the widget adapts it to
the same contract (`web/widget/host.js`).

## What the widget does with the agent's commands

The agent's server sends only these semantic commands, derived from verified tool results
(never written by the model). Unknown types are rejected and reported.

| command | widget action |
|---|---|
| `show_products` | `showSearch(search)`, so the page shows the same filters, order and products the agent used |
| `highlight_products` | `locate(id, {reveal: true})` for each id, scroll the first into view, draw numbered rings; replaced by the next highlight, removed when the element leaves the page, at the next message, or after a few seconds |
| `show_product_preview` | a card in the conversation (photo, name, price, key specs) with an Open button that calls `openProduct` when the visitor clicks it |
| `open_cart` | `openCart()` |
| `show_cart_proposal` | a card with the exact line (product, option, quantity, price) and Add / Not now buttons. Nothing is added until the visitor clicks Add: the widget then posts `POST /api/v1/cart/proposals/{id}/confirm` with a key made once per offer (a retry or a second click is the same effect, added once), shows the outcome (`added`, `already_added`, `changed`, `expired`; on a commerce site also `refused`, `cart_expired`, `unknown`, `in_progress`), and on `added` calls `addToCart` so the page's cart follows. On a commerce site the line is already in the shop's own cart: the widget does not call `addToCart`, reads the storefront's cart (same origin) and says "added" only when the line is there (otherwise "added to another cart: reload", acked as a failed `cart_mirror`), and fires the storefront's `wc-blocks_added_to_cart` event ([ADR 0009](adr/0009-shop-cart.md)) |

| `go_to_page` | `{path, section?}`: once the reply is complete (in voice: once voice ends), `openPage(path)` (paths of this site only; anything else is rejected); on the new page the conversation is restored, the panel opened and `section` framed |
| `highlight_section` | `{section}`: `locateSection(section)`, scroll it into view and frame it, like a product highlight |

After each turn the widget reports what happened to every command (`done`, `failed`,
`rejected`, `stale`) to `POST /api/v1/turns/{turn_id}/ui-acks`.

## What the widget keeps in the browser

On load the widget asks the agent for a visitor token for its site
(`POST /api/v1/widget/bootstrap`) and keeps it in the site's `localStorage`
(`vagent:<site>:visitor`), so a returning browser is the same anonymous visitor; every call
then carries it as `Authorization: Bearer`. The current conversation's session id is kept
in `sessionStorage` (the tab). Neither holds anything about the person.

## Voice

When the site has a voice profile and the deployment has voice on, bootstrap answers
`voice: true` and the widget shows a microphone button. Voice needs, on the host page:

- HTTPS (browsers give the microphone only to secure pages), and the microphone not
  blocked by the page's `Permissions-Policy`; inside an iframe, `allow="microphone"`.
- If the page has a Content Security Policy: `connect-src` must allow the agent's
  `wss://` origin (the voice socket) and, on a deployment that serves voice over WebRTC,
  the LiveKit server's `wss://` URL; `script-src` the agent's origin (the widget, its audio
  worklet `voice-worklet.js` and the WebRTC client are modules served from there).

Bootstrap also says how voice travels (`voice_transport`). Over the socket, the widget
asks for a one-use ticket (`POST /api/v1/voice/tickets`) and opens
`wss://<agent>/api/v1/voice/ws` with it; the visitor token never goes in a URL. Over WebRTC
(`livekit`), it asks for a room (`POST /api/v1/voice/livekit`) and joins it with a token
for that room only; if the first room never gets ready (the LiveKit server cannot be
reached from the visitor's network), it uses the socket instead. The microphone runs with
the browser's echo cancellation, noise suppression and gain control; on the socket, where
echo cancellation is not available, it is muted while the agent speaks (the agent can then
not be interrupted by voice); over WebRTC there is no such fallback. While the visitor
speaks the microphone button shows the level and their words appear as they speak where
the browser can recognise speech from the microphone track (desktop Chrome); the agent's own
transcript replaces them once the turn ends. Spoken turns are saved to the same conversation as
typed ones. While voice is on, typing waits (stop voice to type); when voice ends (the
visitor, its time limit, or an error) the text box works as before. Page commands from a
spoken turn are the same as from a typed one, with one exception: `go_to_page` waits
until voice ends (opening another page would end the conversation), so during voice the
agent names the section aloud and the page opens when the visitor stops. Voice never adds
to the cart: the offer card's button does, as in text. If the connection drops (a network
change, or the service restarting for a release), the widget reconnects to the same
conversation for up to about 30 seconds before it ends voice.

## Page state the widget adds

`highlighted` (the ids it is highlighting) and `recent` (a short trail such as
`category earbuds`, `sort price_asc`, `opened NB-PH-001`). The state is sent with a message
only when it changed since the last one.

## Test host

`web/test-host/` is a minimal page implementing this contract over the catalog fixture. The
browser tests (`tests/test_browser_e2e.py`) run the widget on it.
