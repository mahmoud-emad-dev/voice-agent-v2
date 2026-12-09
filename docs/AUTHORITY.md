# Authority: what the agent may do, and who decides

The model proposes; deterministic code decides. Every change the agent makes on the page or
in the shop comes from one of the sources below, is checked by code before it happens, and
is recorded with its source in the turn record or the ledger.

```text
model tool call -> ToolRunner (known tool, site data, validated args, rounds, timeouts)
  -> application service -> verified result + DomainEvents
  -> InteractionDispatcher -> allow-listed UICommands -> widget -> host page API -> acks
visitor click on a cart offer (or a clear yes in the next turn) -> confirm -> CartService (revalidate, once) -> ledger
```

## Classes

| class | examples | who may trigger it | checks before it happens | recorded as |
|---|---|---|---|---|
| **read** | `search_products`, `get_product`, `get_policy`, `get_cart`, `lookup_order` and `check_return` (the shop's own order proof), `search_docs` (a help site's pages) | the model, through a tool call | tool offered to this site; arguments validated (types, site vocabularies, ranges); duplicate calls answered from the turn's cache; rounds bounded (3) and each call timed out (2 s; a delegated call may wait longer, inside its job's deadline) | `tool_calls` in the turn record (status, arguments, timing, result size) |
| **UI (from verified events)** | `show_products`, `highlight_products` (referenced), `show_product_preview`, `open_cart`; on a help site `go_to_page`, `highlight_section` (from `show_docs_section`) | the InteractionDispatcher, from a verified tool result | an allow-listed command type; product ids only from verified results or the visitor's page; a page and section only if the imported help pages have them (a path of the same site, never a URL); the widget rejects unknown types and any path that leaves the site | `ui_commands` with `source: event`; widget acks (`ui_ack` records) |
| **UI (reply-named highlight)** | `highlight_products` (recommended) | the InteractionDispatcher, from the model's reply text | highlight only; ids must already be verified in this turn or visible on the page and exist in the catalog; at most 4; never a preview, navigation or cart change | `ui_commands` with `source: reply_names` |
| **proposal** | `propose_add_to_cart` | the model, through a tool call | everything for read, plus: the line is resolved from catalog data only (product, variant from the visitor's options, quantity within stock, the variant's own price); out-of-stock or unchosen options are refused with a hint; nothing changes | `tool_calls`, `cart_line_proposed` event, `show_cart_proposal` command |
| **proposal** | `request_return` (sites with returns on) | the model, through a tool call | the order proof as for `lookup_order`; the shop's facts decide (delivered, within the site's return window, item in the order, quantity, no return open); a refusal names its reason; nothing is sent | `return_proposed` event, `show_return_proposal` command, a `workflows` row |
| **effect** | sending a return to the shop | only the visitor's click on the return card (`POST /api/v1/returns/{id}`, confirm or cancel, with an idempotency key) | the request belongs to this visitor and site and is at most 15 minutes old; revalidated against the shop before the send; one click holds a claim, renewed in the same write that records the effect as pending, and a click that lost it does not send; after a crash or a lost answer the shop is read back for the request's reference before anything is sent again, under the same reference ([ADR 0014](adr/0014-orchestration.md)) | `workflows` row history and receipt |
| **effect** | adding a proposed line to the cart | the visitor's click on the offer card (`POST /api/v1/cart/proposals/{id}/confirm`), or their own next words after the offer (`confirm_add_to_cart`), read by code: a clear yes adds, an unsure answer gets one short question | the offer belongs to this session and site and is at most 15 minutes old; price and stock are revalidated against the catalog; check and write are atomic; an offer is applied at most once whatever the clicks, retries or keys. On a commerce site: revalidated against the shop's live offer, added to the shopper's own cart in the shop (the storefront's cart token, sent by the widget, never stored), claimed before the one request, an unanswered request reconciled from the cart and never retried blindly ([ADR 0009](adr/0009-shop-cart.md)) | `cart_effect` ledger record (status, idempotency key, SKU, quantity, price) |
| **edit** | `edit_cart` (quantity, remove, option, discount code), `fill_checkout` (delivery details and the payment method the visitor named) | the model, through a tool call | the visitor's own request in this conversation; the shop applies the change and answers with the cart after it; routine and reversible; never card details, never an order | `cart_updated` and `checkout_updated` commands |
| **effect** | placing an order (sites with the guided checkout) | the visitor's click on the review, or their next turn after `review_order` read the order out (`confirm_order`) | for a spoken or typed answer, code checks the visitor's own words, never the model's text: a clear yes or confirmation and nothing else, within 60 seconds of the question; for both, the cart is read again and any change in lines, prices, address, delivery or payment refuses it; one claim per confirmation, stored, so repeats and restarts get the first outcome; sent once, never retried | `checkout.*` log events; the order claim (status, key, total) |
| **memory** | `remember_preference`, `forget_preference` | the model, through a tool call, only for a visitor with a token | a fixed set of keys and a short one-line value; the preference counts as stated by the visitor only when the tool's quote is in the visitor's own message this turn and contains the value; otherwise it is an inference, refused unless the deployment stores inferences, and it never replaces a stated one; scoped to the visitor | `tool_calls` (status); the row keeps kind, confidence, session and expiry |
| **not allowed** | taking card details or a payment, setting prices or discounts, placing an order without the visitor's confirmation of that exact order, arbitrary page or DOM actions | nobody through the agent | no tool exists; the site profile states it; evals check that replies do not claim it | evals `t-34..t-36`, `c-07` |

## Why the reply-named highlight is acceptable

Replies often name a product the model chose from verified results ("the cheapest is the
Galaxy Watch"). Highlighting it is the most useful page change, and the model has no tool for
it. The dispatcher matches names in the reply only against products that are already verified
in the turn or visible on the page, so a name the model invents cannot reach the page, and
the effect is a short-lived ring around an element the page itself located. It never opens,
previews, navigates or changes anything.

Limits: names are matched by the catalog's English and Arabic names (also without the brand
or a trailing note in brackets). A product the reply names in another spelling is not
highlighted; that loses a highlight, never adds a wrong one.

## Delegated work has no authority of its own

A voice front that delegates (P11) asks in words. Who the visitor is, the site, the session and
the tools come from the application; the request has no field for them and an extra one is
refused. The backend run passes the same ToolRunner, proposals and clicks as any turn. A
specialist has fewer tools than the single agent, and a stronger model has the same tools as the
one it replaces. What the front says the visitor asked is a hint: rules that need the visitor's
own words read the transcript.

## Who may confirm an offer

A confirm needs the visitor's token (signed by the server for one tenant, site and anonymous
visitor) and the session id; a session answers only to its own visitor, so a session id read
by someone else is not enough on its own. A page on another origin cannot send the confirm
from a browser: the JSON request needs a CORS preflight, and only configured shop origins pass
it. What remains is script running on the shop's own page, which can read both the token and
the id: it acts as that visitor. The effect is a line in the visitor's cart (on a commerce
site, the shop's own cart named by the storefront's cart token), never an order or a
payment; offers expire after 15 minutes and each applies once. An order has its own confirmation,
bound to a digest of the order the visitor saw or heard.

A commerce site's widget bootstrap is accepted only from its listed storefront origins. The
Origin header binds browsers only: a client outside a browser can send any Origin and get a
visitor token for that site. That token reaches only its own sessions and the effects above;
if a merchant needs more, a per-site bootstrap key is the next step.

## What model text never does

Model text is never authorization. "Done, I added it" changes nothing (the cart service is
called only by the confirm endpoint), and "yes, confirm" typed by the visitor is a message,
not a click. The widget's Add button is the only path to the effect.

The same holds for speech (P8): a spoken "yes", "تمام" or "add it now" is words in a
transcript. Voice may find products, explain them and propose a cart line (the offer card
appears); it is offered no tool that adds, confirms or pays, and the card's click is still the
only path to the effect. A provider cancelling a tool call drops a result it no longer wants;
it never undoes an effect the application committed.

## How voice counts against the limits

A voice connection is admitted like a turn (its ticket passes the per-IP, per-site and daily
limits). The spoken turns inside it are not counted one by one; the connection is bounded by
the site's session cap (10 minutes by default), by microphone pacing (audio faster than
speech closes it) and by the number of connections a process serves. Counting spoken turns
against the daily cap is in the backlog.
