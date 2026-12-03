---
title: Refunds and cancellations
doc_id: refunds-and-cancellations
tier: all
updated: 2026-11-17
tags: [refunds, cancellation, billing, duplicate-charge]
---

# Refunds and cancellations

This policy sets out when a charge can be refunded, how refunds are paid, and how a subscription is cancelled on each plan.

## Refund windows by plan

| Situation | Refund | Who decides |
|---|---|---|
| Pro charge, monthly or annual, within 30 days of the charge | Full refund | Self-serve through Nimbus Assist |
| Duplicate or erroneous charge, any plan, within 90 days of the charge | Full refund | Self-serve through Nimbus Assist on Pro and Free, CSM on Enterprise |
| Pro annual charge, more than 30 days after the charge | Prorated refund for unused full months | Human approval required |
| Pro monthly charge, more than 30 days after the charge | No refund | Not applicable |
| Any Enterprise charge | Governed by the contract | Account CSM approval required |

The window is counted in calendar days from the date of the charge, not from the date the account was created.

## Full refunds on Pro within 30 days

Any Pro charge can be refunded in full within 30 days of the charge. This applies to monthly and annual billing, to the first charge and to renewals. The customer does not need to give a reason. Day 30 is the last day of the window: a request made on day 31 or later is handled under the rules for charges older than 30 days.

## Duplicate and erroneous charges

A duplicate charge is a second charge for the same billing period, for example two identical charges on the same day. An erroneous charge is one that should not have been made, for example a charge after a confirmed cancellation.

Both are refunded in full when they are reported within 90 days of the charge, on any plan. Only the incorrect charge is refunded and the subscription continues. Before refunding, the agent confirms in the billing history which charge is the duplicate, using the charge ids, which look like ch_80012.

A duplicate or erroneous charge that is reported more than 90 days after the charge is not refunded automatically. It is escalated to the billing team for review.

## Pro annual refunds after 30 days

After the 30-day window, an annual Pro subscription can receive a prorated refund for unused full months. A month that has started counts as used. This refund is not self-serve: it needs approval from a human agent, so Nimbus Assist opens a ticket and does not promise an amount.

Example: a 5-seat annual subscription costs 5 x $490 = $2,450.00. The customer asks to cancel four and a half months after the charge. Five months count as used, seven full months are unused, and the prorated refund under review is $2,450.00 x 7 / 12 = $1,429.17.

## Enterprise refunds

Enterprise refunds are governed by the contract and always need approval from the account's customer success manager. They are never self-serve. Nimbus Assist escalates the request to the CSM and does not state whether a refund will be granted.

## How refunds are paid

Refunds go back to the original payment method. They cannot be sent to a different card or account, and they are not converted to account credit unless the customer asks for credit.

A refund takes 5 to 10 business days to appear, depending on the bank. The customer receives an email confirmation with a refund reference when the refund is issued. If the refund has not arrived after 10 business days, the customer should contact support with the refund reference so the billing team can trace it.

## Requesting a refund

1. Tell Nimbus Assist or the support team which charge the request is about. The charge id or the invoice date is enough.
2. Verify identity. A refund is a sensitive action, so the account email and the last two digits of the account PIN are required.
3. The agent checks the charge date and the plan against the refund windows.
4. If the refund is self-serve, the agent states the amount and asks the customer to confirm before issuing it.
5. If the refund needs approval, the agent opens a ticket and gives the customer the ticket id.

## Cancelling a Pro subscription

Pro can be cancelled at any time, from Settings > Billing > Plan or through Nimbus Assist. Cancellation is a sensitive action and needs identity verification with the account PIN.

After cancellation the workspace keeps full Pro access until the end of the paid period, and no further charges are made. There is no refund for a partial period: cancelling halfway through a month does not return half of that month. When the paid period ends, the workspace moves to the Free plan and Free limits apply. Files are kept.

A customer who cancels within 30 days of a charge can ask for the full refund of that charge instead of keeping access until the end of the period.

## Cancelling an Enterprise contract

Enterprise cancellation follows the contract. Written notice must be received at least 90 days before the renewal date. The request is handled by the account CSM, so Nimbus Assist always escalates it and does not confirm a cancellation itself.

When the renewal date is fewer than 90 days away, the notice period for that renewal has been missed. The CSM reviews the contract terms and explains the options to the customer.

## Cancelling compared with closing an account

Cancelling a subscription stops future charges and returns the workspace to the Free plan. The workspace and its files remain. Closing an account is a separate, permanent step that deletes the workspace data, see the data export and retention policy.

## Worked examples

Duplicate charge. A 12-seat Pro workspace on monthly billing shows two charges of $588.00 on the same day. The second charge is a duplicate. It was made 3 days ago, well inside the 90-day window, so it is refunded in full to the original payment method. The first charge and the subscription are not changed.

Annual plan after the window. An 8-seat workspace paid $3,920.00 for an annual Pro subscription 45 days ago and asks for the money back. The 30-day window for a full refund has passed. Because the subscription is annual, a prorated refund for unused full months is possible: two months have started, so ten full months are unused, and the amount under review is $3,920.00 x 10 / 12 = $3,266.67. A human agent must approve it, so Nimbus Assist opens a ticket instead of issuing the refund.

Monthly plan after the window. A customer on monthly billing asks for a refund of a charge made 40 days ago. Monthly charges are not refunded after 30 days. The most recent monthly charge, made 10 days ago, is still inside its own 30-day window and can be refunded in full.

Enterprise outage. An Enterprise customer asks for a refund for a month in which the service was down. Enterprise refunds go to the account CSM. A missed uptime commitment is normally settled with an SLA service credit, which is also requested through the CSM, within 30 days of the incident.

Old duplicate. A customer finds a duplicate charge from four months ago. That is more than 90 days after the charge, so it is not refunded automatically. Nimbus Assist escalates it to the billing team for review.
