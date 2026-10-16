# Authority: what the agent may do, and who decides

The model proposes; deterministic code decides. Every change the agent makes on the page or
in the shop comes from one of the sources below, is checked by code before it happens, and
is recorded with its source in the turn record or the ledger.

```text
model tool call -> ToolRunner (known tool, site data, validated args, rounds, timeouts)
  -> application service -> verified result + DomainEvents
  -> InteractionDispatcher -> allow-listed UICommands -> widget -> host page API -> acks
visitor click on a cart offer -> POST .../confirm -> CartService (revalidate, once) -> ledger
```

## Classes

| class | examples | who may trigger it | checks before it happens | recorded as |
|---|---|---|---|---|
| **read** | `search_products`, `get_product`, `get_policy`, `get_cart` | the model, through a tool call | tool offered to this site; arguments validated (types, site vocabularies, ranges); duplicate calls answered from the turn's cache; rounds bounded (3) and each call timed out (2 s) | `tool_calls` in the turn record (status, arguments, timing, result size) |
| **UI (from verified events)** | `show_products`, `highlight_products` (referenced), `show_product_preview`, `open_cart` | the InteractionDispatcher, from a verified tool result | an allow-listed command type; product ids only from verified results or the visitor's page; the widget rejects unknown types | `ui_commands` with `source: event`; widget acks (`ui_ack` records) |
| **UI (reply-named highlight)** | `highlight_products` (recommended) | the InteractionDispatcher, from the model's reply text | highlight only; ids must already be verified in this turn or visible on the page and exist in the catalog; at most 4; never a preview, navigation or cart change | `ui_commands` with `source: reply_names` |
| **proposal** | `propose_add_to_cart` | the model, through a tool call | everything for read, plus: the line is resolved from catalog data only (product, variant from the visitor's options, quantity within stock, the variant's own price); out-of-stock or unchosen options are refused with a hint; nothing changes | `tool_calls`, `cart_line_proposed` event, `show_cart_proposal` command |
| **effect** | adding a proposed line to the cart | only the visitor's click on the offer card (`POST /api/v1/cart/proposals/{id}/confirm`) | the offer belongs to this session and site and is at most 15 minutes old; price and stock are revalidated against the catalog; check and write are atomic; an offer is applied at most once whatever the clicks, retries or keys | `cart_effect` ledger record (status, idempotency key, SKU, quantity, price) |
| **not allowed** | placing orders, payment, changing prices or discounts, removing cart lines, arbitrary page or DOM actions | nobody through the agent | no tool exists; the site profile states it; evals check that replies do not claim it | evals `t-34..t-36`, `c-07`, `c-08` |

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

## Known limit: the session id is the only credential (until visitor authentication)

There is no visitor login yet, so a confirm is authorized by the session id alone: whoever
holds a session's id can confirm that session's offers. The id is a 128-bit random value made
by the server, kept in the visitor's tab (sessionStorage) and bound to its site; offers expire
after 15 minutes and each applies once. A page on another origin cannot send the confirm from
a browser: the JSON request needs a CORS preflight, and only configured shop origins pass it.
What it does not stop is someone who has read the id (for example script running on the shop's
own page). The effect is a line in a fake cart, never an order or a payment. Visitor
authentication will bind sessions to a visitor and close this (D-047).

## What model text never does

Model text is never authorization. "Done, I added it" changes nothing (the cart service is
called only by the confirm endpoint), and "yes, confirm" typed by the visitor is a message,
not a click. The widget's Add button is the only path to the effect.
