---
title: Account security
doc_id: account-security
tier: all
updated: 2026-11-14
tags: [security, password, lockout, two-factor, sign-in]
---

# Account security

This policy covers passwords, sign-in lockouts, two-factor authentication, and what to do when an account may be compromised.

## Resetting a password

A password is reset through a link sent by email. On the sign-in page choose "Forgot password" and enter the account email. Nimbus Assist can also send the link.

- The reset link is valid for 60 minutes.
- The link can be used once. Requesting a new link cancels any earlier one.
- The link is only ever sent to the email address on the account.

A password reset needs only the account email. The account PIN is not required, because the link goes to the registered address and nothing changes until the owner of that mailbox uses it. If the email does not arrive, check the spam folder and confirm the address is the one on the account before requesting another link.

## Account lockout

An account is locked after 5 failed sign-in attempts in a row. The lockout lasts 30 minutes and then clears by itself. A successful password reset does not shorten the lockout.

Support can lift a lockout early. Lifting a lockout is a sensitive action: the customer must verify with the account email and the last two digits of the account PIN. Nimbus Assist can lift the lockout for a customer who has passed that check.

Repeated lockouts on an account the customer is not trying to sign in to can mean someone else is guessing the password. In that case the customer should reset the password, turn on two-factor authentication, and report it as a security concern.

## Two-factor authentication

Two-factor authentication (2FA) is available on all plans: Free, Pro, and Enterprise. Each member turns it on from Settings > Security > Two-factor authentication, using an authenticator app. Recovery codes are shown once during setup and should be stored somewhere safe.

On Enterprise, 2FA is enforced for the whole organization. Members cannot turn it off, and a new member must set it up at first sign-in. On Free and Pro it is optional and recommended.

## Losing access to two-factor authentication

A member who loses their authenticator device signs in with a recovery code and sets up 2FA again. If the recovery codes are also lost, support must confirm the member's identity before 2FA is reset. Because this removes a security control, the request is escalated to the security queue and is not completed by Nimbus Assist.

## Troubleshooting sign-in problems

Most sign-in problems have one of these causes:

- The password is rejected. Check the email address and that caps lock is off. After 5 failed attempts in a row the account locks for 30 minutes, so it is better to stop after a few tries and reset the password instead.
- The account is locked. Wait 30 minutes for the lockout to clear, or ask support to lift it early, which needs the last two digits of the account PIN.
- The reset email did not arrive. Look in the spam folder and confirm that the address is the one on the account. Only the newest reset link works, and each link is valid for 60 minutes.
- The reset link says it has expired. More than 60 minutes passed, or a newer link was requested. Request a fresh link and use it straight away.
- The two-factor code is rejected. Codes depend on the time, so check that the phone's clock is set automatically. If the authenticator app is not available, sign in with a recovery code.
- The sign-in page redirects to a company login page. The organization uses single sign-on, an Enterprise feature. The password is managed by the company identity provider, so the company IT team resets it, not Nimbus Cloud.
- Sign-in succeeds but a suspended notice is shown instead of the workspace. The workspace has been past due for more than 30 days. A workspace owner or billing admin must pay the outstanding balance to restore access.

If none of these apply, contact support with the email address on the account and the time of the last failed attempt.

## Suspected compromise

Signs of a compromised account include sign-in alerts from unknown locations, files shared that the member did not share, and password reset emails the member did not request.

1. Reset the password immediately.
2. Turn on 2FA, or set it up again if it was already on.
3. Rotate any API keys the account created.
4. Tell support. The case is escalated to the security queue at high priority, on every plan.

Nimbus Assist never asks for a password, a full PIN, or a 2FA code. A message that asks for any of these is not from Nimbus Cloud.
