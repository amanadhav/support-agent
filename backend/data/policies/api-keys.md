---
title: API keys
doc_id: api-keys
tier: all
updated: 2026-11-01
tags: [api-keys, rotation, security, integrations]
---

# API keys

API keys let scripts and integrations access a Nimbus Cloud workspace. This policy covers who can use them, how to rotate them, and what to do if one is exposed.

## Availability

API keys are available on the Pro and Enterprise plans only. Free workspaces cannot create API keys. Keys created during a Pro trial stop working if the trial ends without a subscription.

Keys are created and managed by workspace owners and admins from Settings > Security > API keys. A new key is shown in full only once, at the moment it is created, so it should be copied to a secret manager straight away.

## Rotating a key

Rotating a key replaces it with a new one. Rotate from Settings > Security > API keys by choosing "Rotate" next to the key.

After rotation the old key keeps working for 24 hours. This overlap gives the team time to deploy the new key without downtime. When the 24 hours are over, the old key is rejected and requests that still use it fail with an authentication error.

Recommended order for a rotation with no downtime:

1. Rotate the key and copy the new value.
2. Update every integration and deployment to use the new key.
3. Confirm that requests succeed with the new key.
4. Let the old key expire at the end of the 24 hours.

## Rotating through support

Nimbus Assist can rotate a key for a verified customer on Pro or Enterprise. API key rotation is a sensitive action: the customer must verify with the account email and the last two digits of the account PIN, and must confirm before the key is rotated.

The new key is never shown in the conversation. It is available only in Settings > Security > API keys to a signed-in owner or admin.

## Exposed or leaked keys

A key that was committed to a public repository, pasted into a chat, or sent by email must be treated as exposed.

1. Rotate the key immediately.
2. Report the exposure to support. Because the old key would otherwise keep working for 24 hours, the case goes to the security queue at high priority and the security team can revoke the old key at once.
3. Review recent activity in the workspace for anything unexpected.

Customers should never paste an API key into a conversation with Nimbus Assist or a support agent. Support identifies a key by its name and the last four characters shown in settings.

## Keys and plan changes

When a Pro workspace is cancelled and moves to the Free plan, its API keys stop working at the end of the paid period. They are not deleted: if the workspace returns to Pro, the same keys work again. A past due workspace in read-only mode can use its keys for read requests only.
