---
name: ship-firearm-order
description: Ship a firearm order from the Pending Order queue - counter, phone, dealer or web - by checking payment and the receiving FFL, disposing the guns to the A&D book and getting the shipment out; also how to cancel one safely.
---

# Ship a firearm order

## Counter, phone and dealer orders

1. `pending_orders` lists what still needs disposing, payment or a shipment push.
2. Money short: `record_payment` (omit the amount to pay the balance; Zelle and ACH need
   `transaction_number`, Check/Money Order its number). Or send the customer a link with
   `send_payment_link`.
3. Receiving FFL: dispose and shipment are refused without a verified, unexpired licence.
   `verify_customer_ffl` checks it with ATF eZ Check and stamps the result.
4. Read the serial numbers and the destination FFL back to the user, then `dispose_order`.
   It books one transfer disposition per gun, takes it out of stock and pushes it to
   FastBound. It is idempotent: a second call skips guns already disposed.
5. `push_shipment` sends the order to ShipStation for a label. If the label was bought
   elsewhere or ShipStation is off, `mark_shipped_manually` instead (refused while a gun is
   not yet disposed).

## Web orders

`pending_web_orders`, then `dispose_web_order`. Do not push web orders to ShipStation: the
store's WooCommerce plugin ships them. A web order collected at the counter is
`web_order_action(action=pickup)`, which opens a paid register ticket; finish it with the
counter-firearm-sale steps.

## Cancelling

A counter, phone or dealer order: `cancel_order` with a `reason` reverses everything in order: the disposition, the stock,
the bound-book entry, the ShipStation shipment and the money collected (`refund_mode`,
`refund_reference`). Use it instead of cancelling documents one by one.

A web order is cancelled and refunded in WooCommerce, never with `cancel_order`; then
`web_order_action(action=reconcile_refund)` nets its Sales Invoice against the refund. If
its guns were already disposed, stop and ask the user.

## Checks

- Month end: `web_order_exceptions` lists web invoices whose stock never left and orders
  shipped in WooCommerce but not disposed here.
- A disposition the book never got: `store_overview` `ad.records`, then
  `boundbook_record_fix`.
