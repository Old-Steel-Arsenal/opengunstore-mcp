---
name: find-unassigned-mail
description: Find customer mail nobody is working on in the CRM - the open conversations with no one assigned - for a daily check or a "which mail is unassigned" question. Search conversations, never leads.
---

# Find unassigned customer mail

## Search conversations, not leads

A customer's mail first lands on a lead, which the POS turns into a conversation (a deal)
within seconds and assigns to an employee there. The lead stays behind as a record of
where the mail came from: it keeps no owner and no assignment. A search of leads therefore
reports every customer as unassigned. Never use `crm_find(kind="lead")` to look for
unassigned mail.

## The search

`crm_find(unassigned=true)` lists the open conversations (not Done, Won or Lost) with no
one assigned. Add `waiting_for_reply=true` to keep only those whose last mail came from the
customer: those are the ones to report first.

Each row has `deal_owner`. A conversation can have an owner and still no one assigned,
when the employee removed their own assignment: nobody sees it in their list, and the
store's automatic assignment leaves it alone because it has an owner. Report these with
the owner's name.

`crm_find(unclaimed=true, waiting_for_reply=true)` is the Inbox: conversations with no
owner at all. It misses the ones above, so it is not a check for unassigned mail.

## What is not missing

- A closed conversation (Done) has no assignment: closing ends it. The customer's next
  mail opens it again for its owner.
- Won and Lost conversations end their assignments too.
- Other mail (vendors, notices, newsletters) stays on leads and is assigned to no one.
- A lead the store wrote to first becomes a conversation when the customer answers.

## Report

For each conversation: its name, the customer, `deal_owner`, the status, and whether the
customer is waiting. Look at one with `crm_deal(deal)`. Assigning is a write: ask before
`crm_lead_action(action="set_owner", kind="deal", owner=..., confirm=true)`, which also
assigns the new owner.
