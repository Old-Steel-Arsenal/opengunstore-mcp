---
name: counter-firearm-sale
description: Sell a firearm at the counter through the register ticket - customer check, the 4473 in FastBound, payment and submit - and get a ticket stuck on its 4473 moving again.
---

# Sell a firearm at the counter

The sale is a register ticket (a draft POS Invoice) on the open register shift. The POS
will not book it until the 4473 for every gun is complete, NICS allows it, it is paid in
full and any price below list is approved.

## 1. Customer

`customer_overview(customer, cart=...)`: banned or overridden, staff alerts, expired ID,
and which agreements the cart still needs signed. Find a customer with `customer_find`;
never create a duplicate.

## 2. Ticket

- A new sale: `pos_ticket(action=open, customer, items=[{item_code, serial_no}])`. Refused
  without an open register shift.
- Tickets already parked: `pos_draft_orders` shows what each still needs (due, card,
  4473 and NICS status).
- Before opening, `preview_order(customer, items=[{item_code, rate, serial}])` shows whether
  each serial is free, its tag price, tax, and whether that rate needs a manager.

## 3. 4473

`start_4473(invoice_name, serial_by_item_row)` maps each invoice item row to its serial and
returns the FastBound URL; the customer and staff complete the form there. Then
`refresh_4473_status(invoice_name)` re-checks it against the bound book and FastBound and
returns a `state` and a `next_step`: follow the `next_step`. `completed`: the 4473 is
done. `repaired_from_ledger`: every gun already had a committed Retail Sale disposition and
the stale flags were restored. `fb_unreachable`: FastBound did not answer.

A form the normal flow left open: `resolve_4473` - `attest_paper` only in Paper 4473 Mode,
only when the staff member says the paper form was completed, and only on the remote
connector (it records the signed-in user as the attester); `redo` and `abandon` are
manager actions with a reason. A 4473 that is complete in FastBound but never synced back:
`manager_override_4473` with a reason, then reconcile the bound book, because it does not
push to FastBound.

Never decide on your own that a 4473 is complete or that NICS proceeded.

## 4. Payment and submit

`pos_ticket(action=tender, ...)` for Cash, Zelle (reference), Check/Money Order
(reference). A card with a processor live: `start_card`, then `poll_card` until approved.
Then `pos_ticket(action=submit)`; the POS runs every check and refuses what is missing.
