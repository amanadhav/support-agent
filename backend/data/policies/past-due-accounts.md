---
title: Past due accounts
doc_id: past-due-accounts
tier: all
updated: 2026-11-08
tags: [past-due, failed-payment, read-only, suspension, billing]
---

# Past due accounts

This policy describes what happens to a paid workspace after a payment fails, and how the owner restores it.

## Past due timeline

Day 0 is the day the payment fails. From that day the workspace is past due.

| Day | What happens | Workspace access |
|---|---|---|
| 0 | Payment fails. The billing contact is emailed. | Full access |
| 3 | First automatic payment retry | Full access |
| 5 | Second automatic payment retry | Full access |
| 7 | Third and final automatic payment retry | Full access |
| 14 | Workspace becomes read-only | View, download, and export only |
| 30 | Workspace is suspended | No member access |

If any retry succeeds, the workspace is no longer past due and the timeline stops. The renewal date does not change.

## Payment retries

After a failed payment Nimbus Cloud retries the charge automatically on day 3, day 5, and day 7. The billing contact receives an email after each failed attempt.

There are no automatic retries after day 7. From then on the workspace stays past due until the owner or a billing admin updates the payment method or pays the open invoice from Settings > Billing. Updating the payment method triggers a new attempt immediately, at any point in the timeline.

## Read-only mode

A workspace that is still past due after 14 days becomes read-only. In read-only mode members can sign in, open files, download them, and run a data export. They cannot upload, edit, or delete files, create sharing links, or invite members. API keys keep working for read requests only.

Read-only mode ends as soon as the outstanding payment succeeds.

## Suspension

A workspace that is still past due after 30 days is suspended. Members can no longer open the workspace. The owner and billing admins can still sign in to the billing page to pay.

Suspension does not delete any data. When the outstanding balance is paid, the workspace is restored with its files, members, and settings as they were.

## Fixing a past due workspace

1. Sign in as a workspace owner or billing admin.
2. Open Settings > Billing > Payment method and check that the card is valid and has not expired.
3. Update the card if needed. A new payment attempt is made straight away.
4. If the payment succeeds, the past due status is cleared and full access returns.

If the card is valid and the payment still fails, the customer should ask their bank whether it is blocking the charge, then contact support. Nimbus Assist can show the past due date, the amount owed, and the next step in the timeline for a verified customer.

## Past due and Enterprise

Enterprise invoices are paid under the terms of the contract, so this timeline does not apply to them. Overdue Enterprise invoices are followed up by the account's customer success manager.

## What past due does not change

A past due workspace keeps its plan, its seats, and its renewal date. Late payment does not add fees. Refund rights are unchanged: charges that were paid earlier are still covered by the refunds and cancellations policy.
