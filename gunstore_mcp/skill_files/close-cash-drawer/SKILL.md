---
name: close-cash-drawer
description: Close the day's cash drawer - record deposits, cash from the bank and expenses, preview the count, and book the close with any over or short - and undo a wrong entry.
---

# Close the cash drawer

Expected cash is the Cash account balance plus the cash of POS invoices not yet
consolidated. A close counts the drawer, closes the POS shifts and books the over or
short. It cannot be reopened by an undo, so preview first.

## 1. Bring the day up to date

`cash_drawer_today` shows expected cash and every line since the last close. Record what
moved through the drawer and is not there yet with
`cash_drawer_record_entry(kind=deposit|from_bank|expense)`:

- An expense needs `expense_account` (one of the accounts `cash_drawer_today` lists) and a
  `memo`, and has a cap. A receipt photo is optional: the user uploads it in the POS as a
  private file and you pass its file URL as `receipt`.
- Money paid to a person selling a gun is booked with the receipt (receive-goods), not here.

## 2. Preview

`cash_drawer_preview_close(counted)` returns `expected`, the variance,
`needs_reason` and `first_count`. Read them to the user.

- A variance at or above the store's threshold needs a `reason`. Ask the user for it; never
  write one yourself.
- `first_count=true`: this store's first count, which adjusts the books to the actual cash
  instead of booking an over or short.

## 3. Close

`cash_drawer_close_day` with the same `counted`, the `reason` if needed, and `expected_seen` = the
previewed `expected`. If the books moved since the preview it is refused: preview again.

## Undo

Every undo is a manager action. `cash_drawer_undo` takes one `entry` or the latest
`close`. An entry cannot be undone once a count came after it, and undoing a seller payment
needs a System Manager. Undoing a close does not reopen the POS shifts.

## Reports

`cash_drawer_closes`, `cash_drawer_entries`, `cash_drawer_log(from_date, to_date)` and, for
the accountant, `cash_drawer_weekly(from_date, to_date)`, whose reconciliation difference
must be 0.00.
