---
title: Identity verification
doc_id: identity-verification
tier: all
updated: 2026-11-16
tags: [verification, pin, security, sensitive-actions]
---

# Identity verification

Support must know who it is talking to before it shares account details or changes anything. This policy defines the two verification levels and what each one allows.

## Verification levels

| Level | What the customer provides | What it allows |
|---|---|---|
| Not verified | Nothing | General policy questions only |
| Level 1 | The email address on the account | Read-only account questions |
| Level 2 | The email address, plus the last two digits of the 4-digit account PIN | Sensitive actions |

General questions about plans, prices, and policies never need verification.

## Level 1: account email

Giving the email address on the account is level 1 verification. It allows read-only account questions: which plan the workspace is on, how many seats it has, when it renews, whether a payment failed, and the status of a trial.

Level 1 does not allow anything that moves money, changes the subscription, or weakens security.

## Sensitive actions that need the PIN

These actions need level 2 verification, which is the account email and the last two digits of the account PIN:

- Refunds.
- Cancellation.
- Plan changes.
- API key rotation.
- Lifting an account lockout.

The account PIN has 4 digits. Support asks for the last two digits only. Nimbus Assist and human agents never ask for the full PIN, and a customer should not share it.

## Password resets

A password reset is the exception: it needs only the account email. The reset link is sent to the address on the account, so the request by itself gives nobody access.

## Wrong PIN attempts

A customer has three attempts to give the correct PIN digits. After three wrong attempts, verification is locked for the rest of the session. Nimbus Assist cannot unlock it and cannot perform any sensitive action in that session.

The case must be escalated: Nimbus Assist opens a ticket so a human agent can verify the customer another way. The lock protects the account owner, because it stops someone from guessing the two digits by trying again and again.

## Forgotten PIN

The PIN is set by the workspace owner when the account is created and can be viewed or changed by a signed-in owner under Settings > Security > Support PIN. A customer who cannot sign in and does not know the PIN is escalated to a human agent for manual verification.

## Why verification works this way

An email address is easy to find, so it is only enough for questions that reveal little. The PIN is known only to the account owner, so it protects the actions that cost money or reduce security. Asking for two digits instead of four means the full PIN is never typed into a chat or said aloud on a call.
