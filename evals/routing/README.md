# routing_v0

Which role should answer a visitor's message on a commerce site (demo-electronics). Written
before the router; `heldout` is never used to write or tune rules, only to measure them once.

Labels:
- `sales`: finding, comparing, product facts, prices, stock, options, adding to the cart.
- `support`: the shop's policies (delivery, returns, warranty, payment), the visitor's
  orders, returning an item, complaints about an order.
- `general`: greetings, thanks, small talk, out of scope, or a message that needs both roles
  at once. General is the single-agent baseline: every tool, the full prompt.

`previous` is the role of the visitor's last turn, when a short follow-up depends on it.
Metric: macro-F1 over the three labels (target >= 0.9 on heldout), plus the rate of
messages sent to the small model (rules could not decide).
