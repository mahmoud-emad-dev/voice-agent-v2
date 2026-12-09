# Host contract: embedding the agent widget

The widget is one module script. A site loads it and implements a small page API (or, on a
WooCommerce shop, declares its page actions, below); the widget never edits the site's DOM
outside that contract. It reads what the visitor sees, asks the page to show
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

**When the service is full or a provider is down** the host has nothing to do: the widget says so in
the visitor's language and keeps their text. The server answers 503 `busy` with `Retry-After` when too
many turns run at once or no voice slot is free, and 429 over a rate limit; a call whose provider
fails ends with a message asking the visitor to type.

On load the widget reads `GET /api/v1/widget/config`. When the deployment keeps visitor
text (`visitor_text_days` set), it shows a one-line notice with the period before the
first message.

## Who sends what (the whole contract in one table)

The rule: the widget collects what the visitor does and sends it to the server; the server
(and the shop behind it) holds the truth and tells the widget what changed after any agent
action. The model never drives the page; every command below comes from a verified tool
result. A new need is added here first, then built. Details of each row are in the sections
below.

**Widget to server**

| what | when | server does | profile / host need |
|---|---|---|---|
| page state (`POST /api/v1/turns` `page`; voice `{"type":"page"}`) | every typed turn; after any page move in voice | grounds the agent in what is on screen (never trusted as prices) | `locate`, `pageState` or the WooCommerce selectors |
| page state `checkout: {open, step, missing}` | with the page state, when the guided checkout changes (`step`: `cart`, `shipping`, `payment`, `review`, `placed`; `missing`: field names only, never values) | while open, a new read-out or cart change refreshes it (`checkout_updated`), never opens it twice | `checkout = "guided"`; bootstrap `page_checkout` says the server reads it |
| `POST /api/v1/checkout/*` (details, rate, payment, coupon, cart) | the visitor edits the guided checkout | sends it to the shop, returns the shop's checkout view; `needs_postcode` says whether the shop requires a postcode for the address's country (its own address rules; true when they cannot be read), and a details step without one is not complete | a shop backend; `checkout = "guided"` |
| `POST /api/v1/cart/proposals/{id}/confirm` | the visitor presses Add on an offer card | adds it to the shop cart once per offer | a cart (shop or session) |
| voice `{"type":"text"}` | typed while voice is on, only after `ready.typed` | one more visitor turn, answered aloud; cuts a reply being spoken | a voice profile |
| voice `{"type":"card"}` | the visitor answered a card while voice is on | tells the voice model what became of it | a voice profile |
| voice `{"type":"shop_cart"}` | the shop's cart token is known or changes | the agent's cart effects use this browser's cart | a shop backend |

**Server to widget** (UI commands; voice messages in "Voice" below)

| command | the server sends it when | widget does | profile / host need |
|---|---|---|---|
| `show_products`, `highlight_products` | a search or recommendation verified products | lists them on the page, then lights them one at a time | `showSearch`, `locate` |
| `show_product_preview` | a verified product is not on screen | a card that opens it | `openProduct` |
| `open_quick_view` and the other quick view commands | the agent opens or steers one product's quick view | the host's own quick view, else the widget's | `capabilities.quick_view` + `quickView()`, else none |
| `show_comparison` and the other comparison commands | a verified comparison | the comparison view and its steps | none |
| `show_cart_proposal` | the agent offers a line | a card with Add; nothing added before Add or a checked spoken yes | a cart |
| `cart_updated` | the agent changed the shop cart (spoken add, quantity, remove, swap, code) | notice, re-read the shop's cart; reload an open guided checkout | `refreshCart()` or the shop's cart event |
| `open_cart` | "open / show my cart", "what is in my cart" | the shop's side cart | `openCart({view: "drawer"})` |
| `navigate` `cart` | only "open the cart page" | the full cart page | `openCart()` or `navigate` |
| `navigate` `guided_checkout` `review` | the visitor asks to check out or review, not in a turn that changed the cart, and the checkout is not open | opens the guided checkout at its review | `checkout = "guided"` |
| `checkout_updated` | the agent changed the order while the guided checkout is open (a cart change, a code, a new read-out) | re-reads it from the shop, tints `changed`, moves to `step` if given; opens nothing | `checkout = "guided"` |
| `navigate` `guided_checkout` `placed` | the shop placed the order on the visitor's checked yes | the success view | `checkout = "guided"` |
| `navigate` `checkout` | the visitor asks for the shop's own checkout page | that page | `navigate` or the WooCommerce urls |
| `navigate` product, category, home, policy | the visitor asks to see that page | that page | `openProduct`, `navigate` |
| `go_to_page`, `highlight_section` | help-site answers point at a page or section | opens it, frames the section | `openPage`, `locateSection` |
| `show_return_proposal` | the agent prepared a return request | a card with Request | a returns workflow |

With `checkout = "host"` the server offers the model no order tools (`review_order`,
`confirm_order`): the shop's own pages take the order, and no guided checkout command is
ever sent. No command asks for a widget mode: the visitor alone switches modes.

## `window.AgentHost` (version 1)

| member | what the widget expects |
|---|---|
| `version` | `1` |
| `getPage()` | `Promise<PageState>`: what the visitor sees now (shape below) |
| `onChange(callback)` | call `callback(PageState)` after every page change (navigation, filters, cart) |
| `showSearch(search, extra?)` | show a search: `{query?, category?, brand?, color?, min_price?, max_price?, in_stock?, on_sale?, use?, sort?}`; `extra` is `{product_ids, total, match_policy}`. Resolve `{ok, product_ids?, policy?, missing?}` with the ids now listed, or `{ok: false, error}`. With `match_policy: "filter"` list the site's own results for those filters (brand and category compared without case or punctuation; a filter, value or order it does not have is an error such as `unknown_brand` or `unsupported_sort`, never dropped). With `"exact_ids"` list exactly `product_ids`, in that order, and name those it does not have in `missing` |
| `capabilities` | optional: `{filters, sorts, exact_ids, page_size}`, what the listing can do in `search_products` terms (filters: `category`, `brand`, `min_price`, `max_price`, `in_stock`, `on_sale`; sorts: `featured`, `price_asc`, `price_desc`, `newest`). Sent with the page state; the agent plans a listing only with these and uses an exact set for anything else |
| `locate(productId, {reveal})` | `Promise<Element \| null>`: the element that represents the product (its card, or the product area on its own page). With `reveal`, render it first if it is further down the current listing. Never scroll; the widget does |
| `products()` | optional: `[{id, element}]`, every product card on the page in screen order. The widget keeps a live index from it (rebuilt after any change of the page) to find cards without calling `locate`, and tells the agent which listed products are in view |
| `openProduct(productId)` | open the product's page; `{ok}` |
| `openCart({view})` | show the shop's cart: `view: "drawer"` its side mini-cart (a host without one shows its cart page), `"page"` (the default) its cart page; `{ok}` |
| `addToCart(productId, {quantity, options})` | optional: add the line to the page's own cart after the visitor confirmed it in the widget; `{ok}` or `{ok: false, error}` |
| `cartToken()` | optional, headless WooCommerce storefronts: `Promise<string \| null>`, this browser's Store API `Cart-Token`. Without it the widget reads `/wp-json/wc/store/v1/cart` on the page's own origin, which only a WordPress-served page has |
| `cartSkus()` | optional, with `cartToken`: `Promise<string[] \| null>`, the SKUs in this browser's cart, read before the widget says "added" |
| `imageUrl(url)` | optional, for a site that serves the shop's product pictures itself: the address to load instead. Every product picture the widget shows (cards, comparison, checkout, workspace) goes through it, the shop's own picture and its fallback alike; a throw or an empty answer keeps the original |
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
`{position, id}`), `product` (`{id, selected}`), `cart_count`, `checkout` (the widget's
guided checkout as shown now: `{open, step, missing}`, `step` one of `cart`, `shipping`,
`payment`, `review`, `placed`, `missing` the names of fields still needed, never values). Product ids are the shop's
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
| `show_products` | `showSearch(search, {product_ids, total, match_policy})`, with verified filters, order and results (`category` is the shop's slug; a host that answers `unknown_category` is retried once with the shop's own name). `category` may join several slugs with `,` (two kinds asked together: one listing of both). `match_policy` `filter` (the default whenever the host's `capabilities.filters` and sorts can say it, and the search has no search words): the site's own listing, which may list more products and in its own order; the recommended products are framed inside it. `exact_ids`, for search words, or a filter or order the listing lacks: exactly these products in this order, under the page's own title. A filter the host cannot apply at all falls back to the exact set when the host has `capabilities.exact_ids`; a native listing that lacks some products stays, and the ack names them `missing`. The ack names the products the page shows (`shown`: cards rendered now), those it lacks (`missing`), the `policy` used, and whether the chat cards were in sight (`cards_visible`); `partial` when some are missing or still on later pages, `failed` when none are listed. `browse: true` means filter only: no cards or product cues. Other listings may include up to three chat `cards` and up to ten `products` for cue matching. Hosts ignore both arrays. |
| `highlight_products` | Up to ten `product_ids` with matching `products`, in order: a sequence lit one product at a time (see "Highlight" below). |
| `show_product_preview` | a card in the conversation (photo, name, price and old price when on sale, key specs) with an Open button that calls `openProduct` when the visitor clicks it |
| `open_cart` | `openCart({view: "drawer"})`: the shop's own mini-cart, in every view (the workspace steps back to the view the visitor had); never the guided checkout. `navigate` to `cart` opens the shop's cart page |
| `cart_updated` | `{action, name, quantity, product_id?}`: the agent changed the shop's cart (an offer accepted aloud, a quantity, a removal, a discount code). A short notice, and the storefront's own cart view refreshed (`wc-blocks_added_to_cart`, or the host's `refreshCart()`), as after the offer card's Add; for `add` the line is checked in this browser's cart as there. No checkout opens and the widget's mode stays: the cart or checkout opens only when the visitor asks |
| `checkout_updated` | `{changed, step?}`: the agent changed the order while the guided checkout is open (a cart line, a discount code, a new read-out). The widget re-reads the checkout from the shop (never this payload), tints each `changed` element (`line:<key>`, `coupon`, `field:<name>`, `rate`, `payment`) and moves to `step` when given; it never opens the checkout itself. The server sends it instead of `navigate` to the guided checkout while the page state reports the checkout open, and with `cart_updated` for a cart change made then |
| `show_cart_proposal` | a card with the exact line (product, option, quantity, price) and Add / Not now buttons. Nothing is added until the visitor clicks Add: the widget then posts `POST /api/v1/cart/proposals/{id}/confirm` with a key made once per offer (a retry or a second click is the same effect, added once), shows the outcome (`added`, `already_added`, `changed`, `expired`; on a commerce site also `refused`, `cart_expired`, `unknown`, `in_progress`), and on `added` calls `addToCart` so the page's cart follows. On a commerce site the line is already in the shop's own cart: the widget does not call `addToCart`, reads the storefront's cart (same origin) and says "added" only when the line is there (otherwise "added to another cart: reload", acked as a failed `cart_mirror`), and fires the storefront's `wc-blocks_added_to_cart` event ([ADR 0009](adr/0009-shop-cart.md)) |
| `show_return_proposal` | a card with the order, item and quantity and Request / Not now buttons. Nothing is sent until the visitor clicks: the widget posts `POST /api/v1/returns/{id}` with `confirm` or `cancel` and a key made once per card, and shows the outcome (`completed` with the return's id, `cancelled`, `expired`, `rejected`, `failed`, or `effect_pending` while the shop answers; `busy` means another click on the same card is being applied; `awaiting_confirmation` that the shop could not be asked just now: the card stays open to press again) |
| `go_to_page` | `{path, section?}`: once the reply is complete (in voice: once voice ends), `openPage(path)` (paths of this site only; anything else is rejected); on the new page the conversation is restored, the panel opened and `section` framed |
| `highlight_section` | `{section}`: `locateSection(section)`, scroll it into view and frame it, like a product highlight |
| `navigate` | `{page, product_id?, options?, category?, topic?}`: show one of the shop's pages, `product` (with these options selected), `quick_view` (the product in a window over the page), `category`, `cart`, `checkout`, `home`, or `policy` (with `topic`: the shop's page for the policy the agent answered from). A host with `navigate(command)` maps it to its own address; others get `openProduct`, `openCart` or a category search. An opened product is framed |

Each entry in `products` is `{product_id, name, brand, model, name_ar?}`: the verified
English display name, brand and model (or the model phrase from the verified title when the
catalog has no separate model field), and the Arabic display name when available. They are
not chat-card data or host instructions. A category navigation lights nothing. A
category-only search (a browse) opens the shop's listing without cards; when the reply names
products from its results, those are highlighted (with their chat cards), and in voice the
browse's products arrive as name cues with `paced: false`: only the products the voice names
light, never the listing's first ones when it names none (`paced` true, the default: they
light one at a time anyway). Live recommendation cues arrive with the tool result,
not in a batch at the end of the reply.

### Highlight

- **Where:** any page on which `locate(id)` returns an element: listing and search results
  (filtered or not; `reveal` renders cards further down), the home page's product grids and
  carousels, and the product page (the product's own area). A product the host cannot
  locate is skipped; category browse (`browse: true`, category navigation) lights nothing.
- **What:** one product, or an ordered set of up to 10 (2 to 5 usually). With more than one,
  every product of the set shows its number at once as a small dark pill inside the card's
  top inline-start corner (its ordinal in the set, kept when another is missing), and the
  active one is framed: a thin accent frame a few pixels outside the card (its own radius),
  a soft shadow and a uniform scale of about 1.025 (none when the card has no room or the
  visitor prefers reduced motion). Numbers use the first corner clear of store tags. A framed
  product then keeps only its number. A later set of the same turn (the server sends the
  reply's named products again each time it names one more) goes on from there: products
  already framed are not framed again and keep their numbers. When the set ends, the frame
  fades and every product it showed keeps its number with a soft outline, until the next
  turn's first highlight, a new listing, a page move, or the end of a later turn that no
  longer talks about them. A single product just fades. When it is replaced or cancelled,
  everything goes. All of it is one settings object in the
  widget (`LOOK` in effects.js: frame, shadow, scale, badge, 240 ms transitions, dwell 2-4 s,
  scroll offsets), overridable by a host's `highlightLook`.
- **When:** in every widget view except expanded (a mode switch keeps the frame on the card,
  moved clear of the new chrome, or cancels it when it cannot be seen). Targets are located
  first (a later listing page or a closed home tab revealed) and the listing the agent asked
  for comes first; a missing or hidden card is never framed. Native voice frames each product
  when its name is heard on the playback clock, and never after the speech
  has played out; while the audio is buffering nothing advances. A voice reply that names none
  of its products frames them in set order from half of its audio, paced over what is left.
  A reliable playback or visible-text cue can replace the current focus after 900 ms.
  Fallback pacing has a 2 s minimum. An interruption, a newer turn or the visitor's own
  navigation stops the sequence at once.
- **Where on screen:** the widget scrolls once, only when needed, so the card is fully in
  view below the page's fixed or sticky header and clear of its own chrome. A side panel moves
  off the card; when the widget still covers it (a phone's half sheet), the widget folds to
  its compact bar.
- **Ack:** a highlight's ack adds `timing`: `source` (`playback`, `text` or `paced`), each
  framed product's ordinal and lag behind its cue (`skew_ms`), and the time it held while the
  audio was buffering. A typed turn sends an initial ack at turn end; a presentation that
  settles after text generation sends a second ack with the same `seq` and `final: true`.

After each turn the widget reports what happened to every command (`done`, `partial`,
`failed`, `rejected`, `stale` when the visitor moved the page, `cancelled` when the
conversation ended or the turn was interrupted, `skipped`) with its detail and time, and for
product commands the ids shown and missing, to `POST /api/v1/turns/{turn_id}/ui-acks`.
A product counts as shown only when its card is rendered on the page; chat cards in a hidden
panel are reported as not in sight.

## WooCommerce: page actions without host code

A WooCommerce shop needs no `AgentHost` of its own: it declares what the agent may do on its
pages, and the widget's bridge (`web/widget/woo.js`) does it on the shop's real pages.
`clients/woocommerce/vagent-companion.php` is a must-use plugin that prints everything below;
a theme can print the markers itself and change the selectors with the `vagent_page_actions`
filter.

```html
<script type="application/json" id="vagent-site">
{"version": 1, "platform": "woocommerce",
 "actions": ["navigate", "search", "highlight", "quick_view", "select_options", "cart_drawer"],
 "content": "#content", "cart_drawer": ".site-header-cart", "cart_count": ".site-header-cart .count",
 "urls": {"home": "/", "shop": "/shop/", "cart": "/cart/", "checkout": "/checkout/"},
 "policies": {"returns": "/refund_returns/#returns", "warranty": "/refund_returns/#warranty"}}
</script>
```

| field | meaning |
|---|---|
| `actions` | the allow-list; anything else is refused and acked as failed. `navigate`: open product, category, cart, checkout and home pages; `search`: show searches on the listing (filters, sort); `quick_view`; `select_options`: choose a product's options on its page; `cart_drawer`: open the cart after the visitor added a line; `highlight`: frame products |
| `content` | the element that holds a page's content: it is swapped when a page opens in the tab |
| `cart_drawer`, `cart_count` | the theme's cart drawer (opened with the classes `vagent-open` and `focus`) and cart count |
| `urls` | the shop's own addresses; only this origin is ever opened |
| `policies` | optional: the shop's page for each policy topic, with the section's id after `#`. After answering from a policy the agent opens that page and frames the section; a topic with no page is declined quietly (acked `rejected`) |

The shop's pages carry `<span hidden data-vagent-sku="SKU">` in each product card and on the
product page, and optionally `data-vagent-section="name"` on sections. A listing URL with
`?vagent_ids=SKU,SKU` shows exactly those products in that order (with the shop's other
filters). The bridge reads product and category addresses from the Store API
(`/wp-json/wc/store/v1/products?sku=`, `/products/categories`).

Searches use the shop's own filters where they exist (category page, `product_brand`,
`min_price`, `max_price`, `orderby`); a search the filters cannot express (words, a use, a
colour, an option, stock) or a complete answer shows exactly the agent's products.

Pages open in the tab: the bridge fetches the page, swaps `content` (and the header cart),
updates the address and the history, starts WooCommerce's variation forms and gallery, and
fires `vagent:navigated` on `document` for the theme's own scripts. The widget, and a voice
conversation, live on; while voice is on, the visitor's own clicks on the shop's links (not
checkout) open in the tab too, and the voice session is told the new page. A page that
cannot be fetched or swapped is loaded normally (voice then ends; the conversation does not).

## Language

The widget shows an AR/EN switch. Its default is the page's language (`<html lang>`, by its
prefix: `en-US` is English); a visitor's choice is kept in `localStorage`
(`vagent:<site>:lang`) and sent as the page state's `lang`. The agent replies only in Arabic
or English, in the site's dialect for Arabic; to any other language it replies in the chosen
one. Voice speaks the chosen language; while voice is on the switch waits, and a press on it
says to stop voice first.

## What the widget keeps in the browser

On load the widget asks the agent for a visitor token for its site
(`POST /api/v1/widget/bootstrap`) and keeps it in the site's `localStorage`
(`vagent:<site>:visitor`), so a returning browser is the same anonymous visitor; every call
then carries it as `Authorization: Bearer`. The current conversation's session id is kept
in `sessionStorage` (the tab). Where the visitor moved the panel is kept in `localStorage`
(`vagent:<site>:pos`). None of these holds anything about the person.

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
the browser can recognise speech from the microphone track (desktop Chrome); when the agent
streams the visitor's words itself (a voice message `{"type": "partial", "text": ...}`, the
words so far), those are shown instead, on every device, and the browser's recognizer is not
used for that session. The agent's final transcript replaces them once the turn ends. Spoken turns are saved to the same conversation as
typed ones. When the voice `ready` message says `typed: true`, words typed while voice is
on go into the same conversation (`{"type": "text"}`) and are answered aloud; otherwise
typing waits (stop voice to type). `ready` also names the `model` serving that connection
(after a fallback model takes over, the next `ready` names it), so the widget can set its
playback per model, and `phone_gain_db` (the site's setting, 0 by default): how much quieter
phones play the voice; other devices ignore it. Page commands from a
spoken turn are the same as from a typed one, with one exception: `go_to_page` waits
until voice ends (opening another page would end the conversation), so during voice the
agent names the section aloud and the page opens when the visitor stops. A spoken add
needs the visitor's own clear yes to the offer, checked by the server, as in text; the offer
card's button always works too. If the connection drops (a network
change, or the service restarting for a release), the widget reconnects to the same
conversation for up to about 30 seconds before it ends voice. When voice cannot start or
ends with an error, the panel says so in a row with a "try voice again" button, and the
text box takes the caret.

## Panel

The panel can be minimised without ending anything (voice goes on): a pill at its corner,
or on a phone a peek bar at the bottom, shows what the agent is doing and its current words;
a tap or Enter brings it back. On a phone the panel is a bottom sheet (half or full height)
dragged by its handle or header, and kept above the on-screen keyboard. On wider screens it
is dragged by its header or moved with Alt + arrow keys, always inside the window; a double
click on the header puts it back in its corner. `agent-widget` carries `data-phase`
(`launcher`, `idle`, `opening`, `listening`, `hearing`, `thinking`, `speaking`,
`interrupted`, `reconnecting`, `error`, `text-fallback`) for a site's own styling or tests.

The site profile may list the views a visitor can reach (`views`, a subset of `closed`,
`ambient`, `compact`, `standard`, `expanded`; `closed` and `standard` always included; the
default is all five). A view left out loses its button (expand, minimise) and is never shown:
a request for it, from the agent, the host or the widget's own placement, goes to the
nearest listed view (expanded and compact to standard; ambient to compact, else voice ends
with the panel), and a stored view the site does not list is not restored. The welcome card
shows the site profile's `name_ar` or `name_en` for the widget's language, else its `name`.

The site profile also names where the visitor checks out (`checkout`): `guided` (the
default) is the widget's guided checkout on the shop's cart; `host` is the shop's own cart
and checkout pages. The cart itself is always the shop's (`open_cart`, `navigate` to `cart`).
With `host`, `navigate` to `guided_checkout` also calls the host's `openCart()`, else its
`navigate` to the cart page, and the guided checkout
never opens (from the agent, the workspace or the widget's "check out here" button). The
ack says `done` when the host opened its cart, else `failed` with the host's reason.

## Page state the widget adds

`in_view` on each visible item that is in the viewport (from the live index), `highlighted` (the ids it is highlighting) and `recent` (a short trail such as
`category earbuds`, `sort price_asc`, `opened NB-PH-001`), and `rev`, when the widget read
the page. The state is sent with a message only when it changed since the last one, and
during voice after every host change, and once scrolling stops when the products in view changed. The server keeps the newest page it
was sent: one with an older `rev` than the page it holds (a late or replayed snapshot) is
ignored. On a product page only the open product is "this one"; cards beside it are not
listed to the model.

## Test host

`web/test-host/` is a minimal page implementing this contract over the catalog fixture. The
browser tests (`tests/test_browser_e2e.py`) run the widget on it.
### Native quick view (optional)

`capabilities.quick_view: true` declares a store-owned product preview.
`quickView(command, {valid, look})` handles the seven quick-view commands and resolves to
`{ok, shown?, missing?, error?, stale?}`. `shown` and `missing` contain canonical
product IDs; details distinguish a missing image, spec or variant. `look` carries
the highlight's frame width, accent and transition. Recheck `valid()` after slow loads and
before changing the UI. Never add to cart from this method.

`quickViewContext()` returns `{element, revision}` (an open surface or null, plus
a revision incremented by visitor interactions that supersede cues).
`clearQuickViewFocus()` removes guided focus without dismissing the dialog.
`getPage().quick_view` reports the current `{product_id, variant_id, tab, image}`,
separately from the underlying route. `image` is one-based; `variant_id` is the store SKU.
The widget offers no view picker inside the preview: the visitor changes the
widget's view only with the widget's own controls.

Ambient and compact present on the host. Standard temporarily uses compact
while the preview is open, without altering saved placement; closing the
preview (its close button, a click outside it, Esc, or a host action that
replaces it) brings back the view the visitor had. Expanded has no quick-view
renderer: opening the workspace closes the shop's preview first, so the two
never show together. None of these transitions ends voice.

A preview the agent opened closes by itself (through `quickView` with
`close_quick_view`) once a later agent turn no longer talks about its product:
that turn sent no command about it and neither the reply nor the visitor's
words named it. The same holds for the workspace's product sheet and the
comparison. One the visitor opened, or has since moved to another product,
stays until the visitor closes it.

A host that moves the widget into an open modal dialog (so it stays usable
while the rest of the page is inert) may do so with `moveBefore()` or a plain
append: either way the widget places itself again, keeping clear of the regions
that dialog marks.
