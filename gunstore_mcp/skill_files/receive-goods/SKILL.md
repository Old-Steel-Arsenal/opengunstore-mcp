---
name: receive-goods
description: Receive goods into the POS - a distributor parcel, a gun bought from a walk-in seller, a purchase or transfer arriving from another FFL, or plain products - so stock, cost, the A&D book and any seller payment are booked once and correctly.
---

# Receive goods

Every firearm enters through one of three tools below, never `add_stock`: they book the
acquisition and push it to FastBound. Each write asks the user to confirm.

## 1. Pick the route

| What arrived | Tools |
|---|---|
| A parcel a distributor shipped (RSR, Sports South) | `distributor_incoming`, then `distributor_receive` |
| A gun a walk-in seller is selling to the store now | `trade_in_intake` |
| Anything else with a serial: a purchase, consignment, gunsmith job or transfer from another FFL or person | `receive_goods_preview`, then `receive_goods` |
| Ammunition, accessories and other non-serialized products | `add_stock` |

A distributor parcel must go through `distributor_receive`, or the order waiting for it never
gets its gun. `distributor_receive` is slow and not idempotent: after a timeout, check
`distributor_incoming` before trying again.

## 2. Before booking

- Check the seller or supplier. A supplier FFL: `verify_supplier_ffl`. A person:
  `customer_overview` (banned, expired ID, unsigned agreements).
- Look for the serial already on file: `receive_goods_preview` with the exact payload you
  intend to submit reports serials already in the POS and unknown item codes.
- Cost and who owns the gun come from the paperwork or from the user. Never guess a cost,
  and never fill in a placeholder; ask, naming the serial.

## 3. Paying a private seller

A paid purchase from a person (`acquisition_source="Individual"`, a blank, `Purchase` or
`Individual` type, and a cost) needs `seller_payment_method` (`Cash`, `Zelle`, `Check`,
`ACH`) and, unless Cash, `seller_payment_reference`. The POS books the payment with the
receipt; without them the receipt is refused. Cash comes out of the drawer, so it shows in
the day's cash close. Consignment, gunsmith work, transfers and dealer purchases take no
payment.

`receive_goods_preview` with the payload shows what Submit will pay the seller. Read it back
to the user before `receive_goods`.

## 4. After booking

- Report the Purchase Receipt and, per gun, its acquisition and whether FastBound took it.
  A push that did not reach the book appears in `store_overview`'s `ad.records`; fix it with
  `boundbook_record_fix`.
- A mistyped serial or a wrong cost is corrected with `correct_firearm` (with a reason),
  not by editing documents.
